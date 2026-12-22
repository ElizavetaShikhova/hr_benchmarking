from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, Field, ValidationError, model_validator

from backend.api.schemas import MetricPeriod, StatisticsQuery
from backend.constants.metrics import METRICS_BY_CODE
from backend.constants.yandex import SYSTEM_PROMPT, TOOL_NAME
from backend.models import Conversation
from backend.services.analytics_service import ArithmeticOperation
from backend.services.statistics_service import StatisticOperation
from backend.services.yandex_client import YandexClient, context_message, json_text, tool_result

EnterpriseId = Annotated[int, Field(gt=0, strict=True)]
Scope = Annotated[list[EnterpriseId], Field(min_length=1)] | Literal["all"]


class MetricStep(MetricPeriod, extra="forbid"):
    operation: Literal["metric"]
    enterprise_id: EnterpriseId
    metric_code: str
    date_from: date

    @model_validator(mode="after")
    def validate_metric(self) -> "MetricStep":
        if self.metric_code not in METRICS_BY_CODE:
            raise ValueError("Выберите показатель из каталога.")
        return self


class StatisticStep(StatisticsQuery):
    operation: StatisticOperation
    date_from: date
    enterprise_ids: Scope


Measure = MetricStep | StatisticStep


class Plan(BaseModel, extra="forbid", str_strip_whitespace=True):
    steps: list[Measure] = Field(min_length=1)
    arithmetic: ArithmeticOperation | None = None

    @model_validator(mode="after")
    def validate_operations(self) -> "Plan":
        if self.arithmetic and len(self.steps) < 2:
            raise ValueError("Для арифметики нужны два операнда в первых двух шагах.")
        for step in self.steps:
            actual = isinstance(step, MetricStep) or step.source == "actual"
            if actual and step.metric_code == "salary_change" and step.comparison_period is None:
                raise ValueError("Для изменения средней зарплаты нужен период сравнения.")
        return self

    @property
    def explicit_enterprise_ids(self) -> set[int]:
        ids = set()
        for step in self.steps:
            if step.operation == "metric":
                ids.add(step.enterprise_id)
            elif step.enterprise_ids != "all":
                ids.update(step.enterprise_ids)
        return ids


HR_TOOL = {
    "type": "function",
    "strict": False,
    "name": TOOL_NAME,
    "description": "Рассчитать запрошенные HR-показатели, статистику и арифметику за один вызов.",
    "parameters": Plan.model_json_schema(),
}


@dataclass(frozen=True)
class ChatReply:
    content: str | None
    result_data: dict
    analysis_plan: dict | None = None


@dataclass(frozen=True)
class RequestedCalculation:
    plan: Plan
    call_id: str


def prepare_conversation(
    client: YandexClient, conversation: Conversation, enterprises: Mapping[int, str], today: date
) -> str | None:
    catalog = json_text({"current_date": today.isoformat(), "enterprises": dict(sorted(enterprises.items()))})
    catalog_hash = sha256(catalog.encode()).hexdigest()
    cloud_id = conversation.yandex_conversation_id
    if cloud_id and conversation.yandex_catalog_hash == catalog_hash:
        return cloud_id

    items = [context_message("user", f"Данные приложения для следующих вопросов.\n{catalog}")]
    if not cloud_id or conversation.yandex_catalog_hash is None:
        items.insert(0, context_message("system", SYSTEM_PROMPT))
    if not cloud_id:
        cloud_id = client.create_conversation(items)
        if not cloud_id:
            return None
        conversation.yandex_conversation_id = cloud_id
    elif not client.add_items(cloud_id, items):
        return None
    conversation.yandex_catalog_hash = catalog_hash
    return cloud_id


def validate_plan(arguments: str, enterprises: Mapping[int, str]) -> Plan | None:
    with suppress(ValidationError):
        plan = Plan.model_validate_json(arguments, strict=True)
        if enterprises and plan.explicit_enterprise_ids <= enterprises.keys():
            return plan
    return None


def plan_question(
    client: YandexClient, conversation_id: str, question: str, enterprises: Mapping[int, str]
) -> RequestedCalculation | ChatReply:
    inputs: str | list[dict] = question
    for _ in range(2):
        reply = client.respond(conversation_id, inputs, tool=HR_TOOL)
        if reply is None:
            return ChatReply(None, {"error": "model_unavailable"})
        if text := reply.text:
            return ChatReply(text, {"status": "clarification_needed", "question": text})
        calls = reply.calls
        if not calls:
            return ChatReply(None, {"error": "model_unavailable"})
        if len(calls) == 1 and calls[0].name == TOOL_NAME:
            call = calls[0]
            plan = validate_plan(call.arguments, enterprises)
            if plan is not None:
                return RequestedCalculation(plan, call.call_id)
            error = {"error": "Неверные аргументы calculate_hr. Сверься со схемой функции и повтори вызов."}
        else:
            error = {"error": "Нужен один вызов calculate_hr со всеми шагами."}
        inputs = [tool_result(call.call_id, error) for call in calls]
    client.add_items(conversation_id, inputs)
    return ChatReply(None, {"error": "invalid_plan"})
