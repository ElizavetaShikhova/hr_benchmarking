import json
from datetime import date, timedelta

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from backend.models import Conversation
from backend.services.question_planner import SYSTEM_PROMPT, Plan, plan_question, prepare_conversation
from backend.services.yandex_client import YandexClient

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
    assert plan.explicit_enterprise_ids == set(enterprises)


@pytest.mark.parametrize("bad_arguments,name", [
    (json.dumps({"steps": [{**STEP, "enterprise_id": 3}]}), "calculate_hr"),
    ("not json", "calculate_hr"),
    (json.dumps({"steps": [STEP]}), "unknown_function"),
])
def test_model_can_repair_invalid_tool_call_and_choose_operand_order(bad_arguments: str, name: str) -> None:
    good = {"steps": [{**STEP, "enterprise_id": 2}, STEP], "arithmetic": "subtract"}
    calls = []

    def provider(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert request.headers["authorization"] == "Api-Key test-key"
        assert request.headers["x-data-logging-enabled"] == "false"
        assert request.url.path == "/v1/responses"
        assert body["tool_choice"] == "auto" and body["conversation"] == "conv-test"
        tool, = body["tools"]
        assert tool["name"] == "calculate_hr" and tool["parameters"] == Plan.model_json_schema()
        assert "messages" not in body
        calls.append(body["input"])
        call = {"id": "item-id", "type": "function_call", "call_id": str(len(calls)),
                "name": name if len(calls) == 1 else "calculate_hr",
                "arguments": bad_arguments if len(calls) == 1 else json.dumps(good)}
        return httpx.Response(200, json={"status": "completed", "output": [call]})

    question = "Вычти найм Севера из найма Юга за сентябрь 2026 года."
    with YandexClient("test-folder", SecretStr("test-key"), transport=httpx.MockTransport(provider)) as client:
        decision = plan_question(client, "conv-test", question, enterprises={1: "Север", 2: "Юг"})
    assert calls[0] == question
    correction, = calls[1]
    assert correction["type"] == "function_call_output" and correction["call_id"] == "1"
    expected = ("Неверные аргументы calculate_hr. Сверься со схемой функции и повтори вызов."
                if name == "calculate_hr" else "Нужен один вызов calculate_hr со всеми шагами.")
    assert json.loads(correction["output"]) == {"error": expected}
    assert decision.plan == Plan.model_validate(good)
    assert decision.call_id == "2"


def test_usage_is_logged_without_question_or_credentials(caplog) -> None:
    def provider(request):
        return httpx.Response(200, json={
            "status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": "За какой период?"}]}],
            "usage": {"input_tokens": 127, "output_tokens": 6},
        })

    with YandexClient("folder", SecretStr("private-test-key"), transport=httpx.MockTransport(provider)) as client, caplog.at_level("INFO", logger="backend.services.yandex_client"):
        plan_question(client, "conv-test", "Закрытый тестовый вопрос", enterprises={})
    assert "plan: input_tokens=127 output_tokens=6" in caplog.text
    assert "Закрытый тестовый вопрос" not in caplog.text and "private-test-key" not in caplog.text


def test_statistics_preserves_the_requested_source() -> None:
    stat = {"operation": "median", "metric_code": "turnover_rate", "enterprise_ids": [1], **PERIOD}
    plan = Plan.model_validate({"steps": [stat, {**stat, "source": "plan"}], "arithmetic": "subtract"})
    assert [step.parameters.source for step in plan.steps] == ["actual", "plan"]


def test_persistent_prompt_and_catalog_updates():
    day = date(2026, 12, 11)
    chat = Conversation()
    calls = []

    def provider(request):
        calls.append((request.url.path, json.loads(request.content)["items"]))
        return httpx.Response(200, json={"id": "conv-test"})

    with YandexClient("folder", SecretStr("fake"), transport=httpx.MockTransport(provider)) as client:
        for enterprises, when in [({1: "Север"}, day), ({1: "Север"}, day), ({1: "Юг"}, day),
                                  ({1: "Юг"}, day + timedelta(days=1))]:
            assert prepare_conversation(client, chat, enterprises, when) == "conv-test"
    assert [path for path, _ in calls] == ["/v1/conversations", "/v1/conversations/conv-test/items",
                                           "/v1/conversations/conv-test/items"]
    assert [[m["role"] for m in items] for _, items in calls] == [["system", "user"], ["user"], ["user"]]
    assert calls[0][1][0]["content"] == [{"type": "input_text", "text": SYSTEM_PROMPT}]
    assert "Юг" in calls[1][1][0]["content"][0]["text"] and "2026-12-12" in calls[2][1][0]["content"][0]["text"]


def test_existing_cloud_conversation_gets_its_prompt_once_after_upgrade():
    chat = Conversation(yandex_conversation_id="previous-id")
    calls = []

    def provider(request):
        assert request.url.path == "/v1/conversations/previous-id/items"
        calls.append(json.loads(request.content)["items"])
        return httpx.Response(503 if len(calls) == 1 else 200)

    with YandexClient("folder", SecretStr("fake"), transport=httpx.MockTransport(provider)) as client:
        args = (client, chat, {}, date(2026, 12, 11))
        assert prepare_conversation(*args) is None and chat.yandex_catalog_hash is None
        assert prepare_conversation(*args) == prepare_conversation(*args) == "previous-id"
    assert len(calls) == 2 and calls[0] == calls[1]
    assert calls[1][0]["role"] == "system"
