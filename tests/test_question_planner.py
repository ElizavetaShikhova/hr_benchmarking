import json
from datetime import date, timedelta
from unittest.mock import Mock

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from backend.constants.yandex import SYSTEM_PROMPT
from backend.models import Conversation
from backend.services.question_planner import Plan, plan_question, prepare_conversation, validate_plan
from backend.services.yandex_client import YandexClient

PERIOD = {"date_from": "2026-09-01", "date_to": "2026-09-30"}
METRIC = {"metric_code": "hires"} | PERIOD
STEP = {"operation": "metric", "enterprise_id": 1} | METRIC
SALARY_CHANGE = {"operation": "mean", "metric_code": "salary_change", "enterprise_ids": "all"} | PERIOD


def model_client(provider: Mock) -> YandexClient:
    return YandexClient("test-folder", SecretStr("test-key"), transport=httpx.MockTransport(provider))


def tool_response(call_id: str, name: str, arguments: str) -> httpx.Response:
    call = {"id": "item-id", "type": "function_call", "call_id": call_id, "name": name, "arguments": arguments}
    return httpx.Response(200, json={"status": "completed", "output": [call]})


@pytest.mark.parametrize(
    "changes",
    [
        {"steps": []},
        {"steps": [STEP | {"date_from": None}]},
        {"steps": [STEP | {"enterprise_ids": "all"}]},
        {"steps": [STEP | {"source": "plan"}]},
        {"steps": [STEP | {"enterprise_id": True}]},
        {"steps": [STEP | {"metric_code": "salary_change"}]},
        {"steps": [SALARY_CHANGE]},
        {"arithmetic": "divide", "steps": [STEP]},
        {"arithmetic": "unknown"},
    ],
)
def test_bad_plan_cannot_start_a_calculation(changes: dict) -> None:
    with pytest.raises(ValidationError):
        Plan.model_validate({"steps": [STEP, STEP | {"metric_code": "dismissals"}]} | changes)


def test_planned_salary_change_needs_a_catalog_but_no_comparison_period() -> None:
    arguments = json.dumps({"steps": [SALARY_CHANGE | {"source": "plan"}]})
    assert validate_plan(arguments, {}) is None
    assert validate_plan(arguments, {1: "Север"}) is not None


def test_all_candidates_and_their_requested_metrics_fit_in_one_plan() -> None:
    enterprises = {i: str(i) for i in range(1, 5)}
    steps = [STEP | {"enterprise_id": i, "metric_code": code} for i in enterprises for code in ("hires", "average_tenure")]
    plan = Plan.model_validate({"steps": steps})
    assert len(plan.steps) == 8
    assert plan.explicit_enterprise_ids == set(enterprises)


@pytest.mark.parametrize(
    "bad_arguments,name",
    [
        (json.dumps({"steps": [STEP | {"enterprise_id": 3}]}), "calculate_hr"),
        (json.dumps({"steps": [STEP | {"date_from": 0}]}), "calculate_hr"),
        ("not json", "calculate_hr"),
        (json.dumps({"steps": [STEP]}), "unknown_function"),
    ],
)
def test_model_can_repair_invalid_tool_call_and_choose_operand_order(bad_arguments: str, name: str) -> None:
    good = {"steps": [STEP | {"enterprise_id": 2}, STEP], "arithmetic": "subtract"}
    provider = Mock(side_effect=[tool_response("1", name, bad_arguments), tool_response("2", "calculate_hr", json.dumps(good))])
    question = "Вычти найм Севера из найма Юга за сентябрь 2026 года."
    with model_client(provider) as client:
        decision = plan_question(client, "conv-test", question, enterprises={1: "Север", 2: "Юг"})

    calls = []
    for call in provider.call_args_list:
        (request,) = call.args
        body = json.loads(request.content)
        assert request.headers["authorization"] == "Api-Key test-key"
        assert request.headers["x-data-logging-enabled"] == "false"
        assert request.url.path == "/v1/responses"
        assert body["tool_choice"] == "auto" and body["conversation"] == "conv-test"
        (tool,) = body["tools"]
        assert tool["name"] == "calculate_hr" and tool["parameters"] == Plan.model_json_schema()
        assert "messages" not in body
        calls.append(body["input"])
    assert calls[0] == question
    (correction,) = calls[1]
    assert correction["type"] == "function_call_output" and correction["call_id"] == "1"
    expected = (
        "Неверные аргументы calculate_hr. Сверься со схемой функции и повтори вызов."
        if name == "calculate_hr"
        else "Нужен один вызов calculate_hr со всеми шагами."
    )
    assert json.loads(correction["output"]) == {"error": expected}
    assert decision.plan == Plan.model_validate(good)
    assert decision.call_id == "2"


def test_usage_is_logged_without_question_or_credentials(caplog) -> None:
    provider = Mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": "За какой период?"}]}],
                "usage": {"input_tokens": 127, "output_tokens": 6},
            },
        )
    )

    with model_client(provider) as client, caplog.at_level("INFO", logger="backend.services.yandex_client"):
        plan_question(client, "conv-test", "Закрытый тестовый вопрос", enterprises={})
    assert "plan: input_tokens=127 output_tokens=6" in caplog.text
    assert "Закрытый тестовый вопрос" not in caplog.text and "test-key" not in caplog.text


def test_statistics_preserves_the_requested_source() -> None:
    stat = {"operation": "median", "metric_code": "turnover_rate", "enterprise_ids": [1]} | PERIOD
    plan = Plan.model_validate({"steps": [stat, stat | {"source": "plan"}], "arithmetic": "subtract"})
    assert [step.parameters.source for step in plan.steps] == ["actual", "plan"]


def test_persistent_prompt_and_catalog_updates():
    day = date(2026, 12, 11)
    chat = Conversation()
    provider = Mock(side_effect=[httpx.Response(200, json={"id": "conv-test"}), httpx.Response(200), httpx.Response(200)])
    with model_client(provider) as client:
        for enterprises, when in [
            ({1: "Север"}, day),
            ({1: "Север"}, day),
            ({1: "Юг"}, day),
            ({1: "Юг"}, day + timedelta(days=1)),
        ]:
            assert prepare_conversation(client, chat, enterprises, when) == "conv-test"
    requests = [call.args[0] for call in provider.call_args_list]
    calls = [(request.url.path, json.loads(request.content)["items"]) for request in requests]
    assert [path for path, _ in calls] == [
        "/v1/conversations",
        "/v1/conversations/conv-test/items",
        "/v1/conversations/conv-test/items",
    ]
    assert [[m["role"] for m in items] for _, items in calls] == [["system", "user"], ["user"], ["user"]]
    assert calls[0][1][0]["content"] == [{"type": "input_text", "text": SYSTEM_PROMPT}]
    assert "Юг" in calls[1][1][0]["content"][0]["text"] and "2026-12-12" in calls[2][1][0]["content"][0]["text"]


def test_existing_cloud_conversation_gets_its_prompt_once_after_upgrade():
    chat = Conversation(yandex_conversation_id="previous-id")
    provider = Mock(side_effect=[httpx.Response(503), httpx.Response(200)])
    with model_client(provider) as client:
        today = date(2026, 12, 11)
        assert prepare_conversation(client, chat, {}, today) is None and chat.yandex_catalog_hash is None
        for _ in range(2):
            assert prepare_conversation(client, chat, {}, today) == "previous-id"
    requests = [call.args[0] for call in provider.call_args_list]
    assert all(request.url.path == "/v1/conversations/previous-id/items" for request in requests)
    calls = [json.loads(request.content)["items"] for request in requests]
    assert len(calls) == 2 and calls[0] == calls[1]
    assert calls[1][0]["role"] == "system"
