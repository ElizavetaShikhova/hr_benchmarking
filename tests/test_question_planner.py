import json
from datetime import date

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from backend.services.question_planner import Plan, plan_question

PERIOD = {"date_from": "2026-09-01", "date_to": "2026-09-30"}
METRIC = {"metric_code": "hires", **PERIOD}
STEP = {"operation": "metric", "enterprise_id": 1, **METRIC}


@pytest.mark.parametrize("changes", [
    {"steps": []}, {"steps": [{**STEP, "date_from": None}]}, {"steps": [{**STEP, "enterprise_ids": "all"}]},
    {"arithmetic": "divide", "steps": [STEP]},
    {"arithmetic": "unknown"},
])
def test_bad_plan_cannot_start_a_calculation(changes: dict) -> None:
    with pytest.raises(ValidationError):
        Plan.model_validate({"steps": [STEP, {**STEP, "metric_code": "dismissals"}], **changes})


def test_all_candidates_and_their_requested_metrics_fit_in_one_plan() -> None:
    enterprises = {i: str(i) for i in range(1, 5)}
    steps = [{**STEP, "enterprise_id": i, "metric_code": code}
             for i in enterprises for code in ("hires", "average_tenure")]
    plan = Plan.model_validate({"steps": steps})
    assert len(plan.steps) == 8
    assert plan.uses_known_enterprises(enterprises)
    assert not plan.uses_known_enterprises({1: "Север"})


def test_model_can_repair_invalid_plan_and_choose_operand_order() -> None:
    bad = {"steps": [{**STEP, "enterprise_id": 3}, STEP], "arithmetic": "subtract"}
    good = {"steps": [{**STEP, "enterprise_id": 2}, STEP], "arithmetic": "subtract"}
    calls = []

    def provider(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert request.headers["authorization"] == "Api-Key test-key"
        assert request.headers["x-data-logging-enabled"] == "false"
        assert body["response_format"]["type"] == ("json_schema" if calls else "json_object")
        context = json.loads(body["messages"][-1]["content"])
        assert context["employee_day_features"]["salary"] == "руб."
        calls.append(context)
        message = json.dumps(bad if len(calls) == 1 else good)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": message}}]})

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        plan = plan_question(client, "Вычти найм Севера из найма Юга за сентябрь 2026 года.",
                             folder_id="test-folder", api_key=SecretStr("test-key"),
                             enterprises={1: "Север", 2: "Юг"}, today=date(2026, 12, 8))
    assert json.loads(calls[1]["previous_plan"]) == bad
    assert calls[1]["validation_feedback"]
    assert plan == Plan.model_validate(good)


def test_clarification_needs_no_placeholder_steps() -> None:
    plan = Plan.model_validate({"clarification": "За какой период рассчитать текучесть?"})
    assert plan.clarification and not plan.steps


def test_clarification_skips_unfinished_steps() -> None:
    plan = Plan.model_validate({"steps": [{**STEP, "enterprise_id": None}], "clarification": "Для какого предприятия?"})
    assert plan.clarification == "Для какого предприятия?"
    assert not plan.steps


def test_statistics_preserves_the_requested_source() -> None:
    stat = {"operation": "median", "metric_code": "turnover_rate", "enterprise_ids": [1], **PERIOD}
    plan = Plan.model_validate({"steps": [stat, {**stat, "source": "plan"}], "arithmetic": "subtract"})
    assert [step.parameters.source for step in plan.steps] == ["actual", "plan"]
