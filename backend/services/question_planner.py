import json
from collections.abc import Mapping
from contextlib import suppress
from datetime import date
from typing import Annotated, Literal

import httpx
from pydantic import AliasPath, BaseModel, ConfigDict, Field, PositiveInt, SecretStr, ValidationError, model_validator

from backend.api.schemas import MetricPeriod, StatisticsQuery
from backend.config import METRICS, METRICS_BY_CODE
from backend.services.analytics_service import ArithmeticOperation
from backend.services.statistics_service import EMPLOYEE_DAY_FEATURES, StatisticOperation

YANDEX_COMPLETIONS_URL = "https://ai.api.cloud.yandex.net/v1/chat/completions"
YANDEX_MODEL = "yandexgpt-5.1"

INSTRUCTIONS = """
Составь JSON-план HR-расчётов. Используй справочник предприятий и показатели из запроса.
Если вопрос нельзя рассчитать, верни пустой steps и напиши пользователю короткий ответ в clarification. При готовом плане clarification=null.
Период и предприятие, указанные для всего вопроса, относятся ко всем его частям. Если параметр действительно пропущен, уточни его.
В clarification обращайся к пользователю простыми словами. Исправления JSON-плана выполни самостоятельно.
Доступны расчёты по предприятиям целиком. Для отдела объясни это ограничение и предложи расчёт для всего предприятия.
Если справочник пуст, объясни это в clarification. Если предприятие не названо и не запрошены все предприятия, уточни его название.
Текущий пользователь не связан с предприятием. Для «моей компании» без названия уточни предприятие.
Используй только заданный период и явно указанные предприятия. current_date нужна исключительно для относительных дат:
при current_date=2026-12-08 «в прошлом месяце» означает 2026-11-01 — 2026-11-30. Без периода спроси, за какой период считать.
Доступные расчёты и их параметры в JSON-плане:
• GET /metrics/{metric_code}: operation="metric", metric_code из каталога, один enterprise_id, date_from и date_to.
• POST /statistics/{operation}: укажи operation (mean, median, min, max, sum или count), metric_code, enterprise_ids,
  date_from и date_to. Для факта source="actual" по умолчанию, для плановых значений source="plan".
Одна статистическая операция сама получает данные и считает итог. Для одной медианы нужен только один шаг median.
Для среднего и медианы плановой текучести — ровно два шага mean и median, оба с source=plan и полным набором предприятий.
count считает число имеющихся значений в выборке. Число сотрудников, наймов и увольнений — headcount, hires и dismissals с operation=metric.
salary — общая выборка окладов сотрудников, average_salary — средняя зарплата предприятия.
В статистике для «по всем предприятиям» используй enterprise_ids="all", для названных предприятий — массив ID.
Периоды включают обе даты. Целый месяц оканчивается в его последний календарный день. Для показателя на одну дату начало равно концу.
Для фактического salary_change в обеих ручках нужны также comparison_date_from и comparison_date_to.
Если из вопроса неясно, с каким периодом сравнивать, спроси об этом в clarification. Не выбирай период сравнения самостоятельно.
Для планового значения и остальных показателей даты сравнения не нужны.
Изменение средней зарплаты в сентябре относительно августа — один шаг salary_change с указанными двумя периодами.
Средняя зарплата отдельно за август и сентябрь — два шага average_salary.
arithmetic — поле верхнего уровня рядом со steps. В steps входят только показатели и статистика. При запросе арифметики помести два операнда первыми в steps. Для «медиана минус среднее» это median, mean и arithmetic="subtract".
Для размаха — max, min и subtract. Для «во сколько раз найм больше увольнений» — hires, dismissals и arithmetic="divide".
Для суммы двух результатов используй arithmetic="add", для их произведения — arithmetic="multiply".
Для сравнения предприятий запроси отдельный результат для каждого из них. Для «по всем предприятиям»
в таком сравнении возьми каждое предприятие из справочника. Если спрашивают ещё один показатель того,
кто окажется первым, запроси этот показатель для каждого кандидата сразу. Все эти расчёты — обычные steps.
Не повторяй шаги. Для вопросов вне HR объясни, с какими показателями помогает чат. Неиспользуемые поля — null.
При повторной попытке исправь previous_plan согласно validation_feedback.
Верни один JSON-объект. Примеры формы ответа:
• Для готового показателя одного предприятия: {"steps":[{"operation":"metric","enterprise_id":7,"metric_code":"dismissals","date_from":"2026-03-01","date_to":"2026-03-31"}]}.
• Для агрегата: {"steps":[{"operation":"median","enterprise_ids":"all","metric_code":"turnover_rate","source":"plan","date_from":"2026-03-01","date_to":"2026-03-31"}]}.
• Для изменения среднего оклада за апрель относительно марта: {"steps":[{"operation":"metric","enterprise_id":7,"metric_code":"salary_change","date_from":"2026-04-01","date_to":"2026-04-30","comparison_date_from":"2026-03-01","comparison_date_to":"2026-03-31"}]}.
• Для отношения: {"steps":[{"operation":"metric","enterprise_id":7,"metric_code":"hires","date_from":"2026-03-01","date_to":"2026-03-31"},{"operation":"metric","enterprise_id":7,"metric_code":"dismissals","date_from":"2026-03-01","date_to":"2026-03-31"}],"arithmetic":"divide"}.
• Для «кто больше нанял за март, Север или Юг?» запроси два шага metric с metric_code="hires" за март, по одному для каждого предприятия.
• При недостающем параметре: {"clarification":"За какой период рассчитать показатель?"}.
ID и даты в примерах иллюстративные. Бери их из вопроса и переданного справочника.
""".strip()


Scope = Annotated[list[PositiveInt], Field(min_length=1)] | Literal["all"]


class MetricStep(MetricPeriod):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["metric"]
    enterprise_id: PositiveInt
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


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    steps: list[Measure] = Field(default_factory=list)
    clarification: str | None = None
    arithmetic: ArithmeticOperation | None = None

    @model_validator(mode="before")
    @classmethod
    def prioritize_clarification(cls, data: object) -> object:
        match data:
            case {"clarification": str(question)} if question.strip():
                return {"clarification": question}
        return data

    @model_validator(mode="after")
    def validate_operations(self) -> "Plan":
        if not (self.steps or self.clarification):
            raise ValueError("Укажите расчёт или задайте уточняющий вопрос.")
        if self.arithmetic and len(self.steps) < 2:
            raise ValueError("Для арифметики нужны два операнда в первых двух шагах.")
        return self

    def uses_known_enterprises(self, enterprises: Mapping[int, str]) -> bool:
        ids = set()
        for step in self.steps:
            if step.operation == "metric":
                ids.add(step.enterprise_id)
            elif step.enterprise_ids != "all":
                ids.update(step.enterprise_ids)
        return ids <= enterprises.keys()


class Completion(BaseModel):
    content: str = Field(pattern=r"\S", validation_alias=AliasPath("choices", 0, "message", "content"))
    finish_reason: Literal["stop"] = Field(validation_alias=AliasPath("choices", 0, "finish_reason"))


def request_completion(
    client: httpx.Client, *, folder_id: str, api_key: SecretStr, instructions: str, context: dict,
    max_tokens: int, response_format: dict | None = None,
) -> str | None:
    payload = {
        "model": f"gpt://{folder_id}/{YANDEX_MODEL}", "temperature": 0, "max_tokens": max_tokens,
        "messages": [{"role": "system", "content": instructions},
                     {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
    }
    if response_format:
        payload["response_format"] = response_format
    headers = {"Authorization": f"Api-Key {api_key.get_secret_value()}", "OpenAI-Project": folder_id,
               "x-data-logging-enabled": "false"}
    with suppress(httpx.RequestError, ValidationError):
        response = client.post(YANDEX_COMPLETIONS_URL, headers=headers, json=payload)
        if response.is_success:
            return Completion.model_validate_json(response.content).content
    return None


def plan_question(
    client: httpx.Client, question: str, *, folder_id: str, api_key: SecretStr, enterprises: Mapping[int, str], today: date,
) -> Plan | Literal["model_unavailable", "invalid_plan"]:
    context = {
        "question": question, "enterprises": dict(enterprises), "metrics": METRICS, "current_date": today.isoformat(),
        "employee_day_features": {code: unit for code, (unit, _) in EMPLOYEE_DAY_FEATURES.items()},
    }
    formats = ({"type": "json_object"}, {"type": "json_schema", "json_schema": {"name": "hr_plan", "schema": Plan.model_json_schema()}})
    for response_format in formats:
        content = request_completion(client, folder_id=folder_id, api_key=api_key, instructions=INSTRUCTIONS,
                                     context=context, max_tokens=2000, response_format=response_format)
        if content is None:
            return "model_unavailable"
        feedback = "Исправь план по переданной JSON-схеме. Если нужны данные от пользователя, верни clarification."
        with suppress(ValidationError):
            plan = Plan.model_validate_json(content)
            if plan.uses_known_enterprises(enterprises):
                return plan
            feedback = "Используй только ID из справочника или уточни у пользователя название предприятия."
        context.update(previous_plan=content, validation_feedback=feedback)
    return "invalid_plan"
