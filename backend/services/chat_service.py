from datetime import date

from fastapi.encoders import jsonable_encoder

from backend.models import Conversation
from backend.repositories.hr_repository import HRRepository
from backend.services.analytics_service import calculate_metric_result, combine_metric_values
from backend.services.question_planner import ChatReply, Measure, Plan, plan_question, prepare_conversation
from backend.services.statistics_service import STATISTIC_HANDLERS
from backend.services.yandex_client import YandexClient, tool_result

ARITHMETIC_FIELDS = {"add": "sum", "subtract": "difference", "multiply": "product", "divide": "ratio"}


def _calculate(repository: HRRepository, step: Measure) -> dict:
    if step.operation == "metric":
        result = calculate_metric_result(repository, step.metric_code, step.enterprise_id, step.period_start, step.date_to,
                                         comparison=step.comparison_period)
    else:
        result = STATISTIC_HANDLERS[step.operation](repository, step.parameters)
    return jsonable_encoder(result) if result is not None else {"status": "insufficient_data", "value": None}


def execute_plan(repository: HRRepository, plan: Plan) -> tuple[dict, dict]:
    steps, results = [], []
    for step in plan.steps:
        params = step.model_dump(mode="json", exclude_none=True)
        steps.append(params)
        results.append(params | _calculate(repository, step))
    if len(steps) == 1:
        return steps[0], results[0]

    saved: dict = {"steps": steps}
    data: dict = {"steps": results}
    values = [row["value"] for row in results]
    if plan.arithmetic:
        result = combine_metric_values(plan.arithmetic, values[0], values[1])
        saved[plan.arithmetic] = [1, 2]
        data[ARITHMETIC_FIELDS[plan.arithmetic]] = result
        values.append(result["value"])

    if None in values:
        data["status"] = "partial" if any(value is not None for value in values) else "insufficient_data"
    else:
        data["status"] = "completed"
    return saved, data


def _new_fields(parameters: dict, result: dict) -> dict:
    if "steps" in parameters:
        return {**result, "steps": [_new_fields(step, row) for step, row in zip(parameters["steps"], result["steps"], strict=True)]}
    return {key: value for key, value in result.items() if key not in parameters}


def answer_question(
    repository: HRRepository, client: YandexClient, conversation: Conversation, question: str,
) -> ChatReply:
    enterprises = {item.id: item.name for item in repository.get_enterprises()}
    conversation_id = prepare_conversation(client, conversation, enterprises, date.today())
    if not conversation_id:
        return ChatReply(None, {"error": "model_unavailable"})

    decision = plan_question(client, conversation_id, question, enterprises=enterprises)
    if isinstance(decision, ChatReply):
        return decision

    saved, data = execute_plan(repository, decision.plan)
    names = {i: enterprises[i] for i in sorted(decision.plan.explicit_enterprise_ids)}
    outputs = [tool_result(decision.call_id, {"enterprises": names, "results": _new_fields(saved, data)})]
    reply = client.respond(conversation_id, outputs)
    content = reply.text if reply else None
    if not content:
        data["error"] = "model_unavailable"
    return ChatReply(content, data, saved)
