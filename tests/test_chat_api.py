import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import BytesIO
from threading import Event
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pydantic import SecretStr
from sqlalchemy import delete, event
from sqlalchemy.orm import Session

from backend import config
from backend.api.auth import hash_token
from backend.api.routes import HR_DATA_TEMPLATE
from backend.main import app
from backend.models import AuthSession, Conversation, Message, User


def model_tool(plan: dict, call_id: str = "hr-1") -> httpx.Response:
    call = {
        "id": f"item-{call_id}",
        "type": "function_call",
        "call_id": call_id,
        "name": "calculate_hr",
        "arguments": json.dumps(plan),
    }
    return httpx.Response(200, json={"status": "completed", "output": [call]})


def model_text(text: str) -> httpx.Response:
    message = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}
    return httpx.Response(200, json={"status": "completed", "output": [message]})


class YandexStub:
    def __init__(self):
        self.catalogs = {}
        self.requests = []
        self.saved_outputs = []
        self.respond = Mock()

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert request.url.host == "ai.api.cloud.yandex.net" and request.method == "POST"
        assert request.headers["OpenAI-Project"] == "test-folder"
        if request.url.path == "/v1/conversations":
            system, catalog = body["items"]
            assert system["role"] == "system" and "calculate_hr" in system["content"][0]["text"]
            assert catalog["role"] == "user"
            cloud_id = f"conv-{len(self.catalogs) + 1}"
            self.catalogs[cloud_id] = json.loads(catalog["content"][0]["text"].splitlines()[-1])
            return httpx.Response(200, json={"id": cloud_id})
        if request.url.path.endswith("/items"):
            assert request.url.path.split("/")[3] in self.catalogs
            self.saved_outputs.extend(body["items"])
            return httpx.Response(200, json={"data": []})
        assert request.url.path == "/v1/responses" and body["conversation"] in self.catalogs
        assert body["model"] == "gpt://test-folder/yandexgpt-5.1" and "messages" not in body
        assert "instructions" not in body and "Ты помогаешь" not in request.content.decode()
        self.requests.append(body)
        return self.respond(body)


@pytest.fixture
def yandex(monkeypatch):
    stub = YandexStub()
    monkeypatch.setattr(config.settings, "yandex_api_key", SecretStr("test-key"))
    monkeypatch.setattr(config.settings, "yandex_folder_id", "test-folder")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", stub.handle)
    return stub


@pytest.fixture
def enterprises(auth_client):
    return {item["name"]: item["id"] for item in auth_client.get("/api/v1/enterprises").json()}


def calculated_data(body: dict) -> dict:
    (item,) = body["input"]
    assert item["type"] == "function_call_output" and item["call_id"] == "hr-1"
    return json.loads(item["output"])


@pytest.mark.parametrize(
    ("operation", "source", "end", "expected", "reply"),
    [
        ("metric", "actual", "2026-09-30", 100 / 3, "Текучесть на Севере в сентябре составила 33,333333333333336 %."),
        ("median", "plan", "2026-09-30", 12.5, "Медиана плановой текучести за сентябрь составила 12,5 %."),
        ("median", "plan", "2026-12-31", None, "В базе нет плановых значений текучести за декабрь."),
        ("metric", "actual", "2026-09-30", 100 / 3, None),
        ("metric", "actual", "2026-09-30", 100 / 3, "  "),
        ("metric", "actual", "2026-09-30", 100 / 3, "ответ\x00"),
    ],
)
def test_chat_preserves_the_calculation_and_saves_the_models_reply(
    auth_client: TestClient,
    conversation: Conversation,
    yandex: YandexStub,
    enterprises,
    operation: str,
    source: str,
    end: str,
    expected: float | None,
    reply: str | None,
) -> None:
    question = f"Какая текучесть за месяц по состоянию на {end}?"
    start = end[:8] + "01"
    status = "insufficient_data" if expected is None else "completed"

    scope = {"enterprise_id": enterprises["Север"]} if operation == "metric" else {"source": source, "enterprise_ids": "all"}
    step = {"operation": operation, "metric_code": "turnover_rate", "date_from": start, "date_to": end} | scope
    yandex.respond.side_effect = [model_tool({"steps": [step]}), httpx.Response(503) if reply is None else model_text(reply)]
    path = f"/api/v1/conversations/{conversation.id}"
    response = auth_client.post(f"{path}/messages", json={"question": question})
    assert response.status_code == 202
    planning, answer = yandex.requests
    assert "tools" in planning and "tools" not in answer
    assert planning["input"] == question
    assert yandex.catalogs[planning["conversation"]]["enterprises"][str(enterprises["Север"])] == "Север"
    result = calculated_data(answer)["results"]
    assert result["value"] == expected and result["unit"] == "%"
    assert "date_to" not in result and "operation" not in result
    if operation == "median":
        assert {"sample_size", "missing_count", "observation_unit"} <= result.keys()
    messages = auth_client.get(path).json()["messages"]
    saved = messages[-1]
    if reply and reply.strip() and "\x00" not in reply:
        assert messages[-2] == response.json()
        assert saved["role"] == "assistant"
        assert saved["content"] == reply
        assert saved["result_data"]["question_id"] == response.json()["id"]
    else:
        assert saved == response.json()
        assert saved["role"] == "user"
        assert saved["content"] == question
        assert saved["result_data"]["error"] == "model_unavailable"
    assert saved["analysis_plan"]["operation"] == operation
    assert saved["analysis_plan"]["date_from"] == start
    assert saved["result_data"]["status"] == status
    assert saved["result_data"]["value"] == expected


def test_chat_retries_invalid_arguments_before_calculating_partial_result(auth_client, conversation, yandex, enterprises):
    question = "Покажи фактическую и плановую текучесть Севера за ноябрь 2026 года и их разницу."
    reply = "Фактическая текучесть — 0 %. План отсутствует, поэтому отклонение рассчитать нельзя."
    period = {"metric_code": "turnover_rate", "date_from": "2026-11-01", "date_to": "2026-11-30"}

    north = enterprises["Север"]
    actual = period | {"operation": "metric", "enterprise_id": north}
    target = period | {"operation": "mean", "source": "plan", "enterprise_ids": [north]}
    invalid = [actual | {"source": source} for source in ("actual", "plan")]
    yandex.respond.side_effect = [
        model_tool({"arithmetic": "subtract", "steps": invalid}, "invalid"),
        model_tool({"arithmetic": "subtract", "steps": [actual, target]}, "corrected"),
        model_text(reply),
    ]
    path = f"/api/v1/conversations/{conversation.id}"
    sent = auth_client.post(f"{path}/messages", json={"question": question})
    assert sent.status_code == 202
    first, retry, final = yandex.requests
    assert first["input"] == question
    (correction,) = retry["input"]
    assert correction["call_id"] == "invalid"
    assert json.loads(correction["output"]) == {
        "error": "Неверные аргументы calculate_hr. Сверься со схемой функции и повтори вызов."
    }
    (output,) = final["input"]
    assert output["call_id"] == "corrected" and "tools" not in final
    results = json.loads(output["output"])["results"]
    assert [step["value"] for step in results["steps"]] == [0, None]
    assert results["difference"]["value"] is None
    answer = auth_client.get(path).json()["messages"][-1]
    assert answer["role"] == "assistant" and answer["content"] == reply
    assert answer["result_data"]["status"] == "partial"
    assert answer["result_data"]["question_id"] == sent.json()["id"]


@pytest.mark.parametrize(
    ("arithmetic", "field", "expected"),
    [("add", "sum", 175 / 6), ("subtract", "difference", 25 / 6), ("multiply", "product", 625 / 3), ("divide", "ratio", 4 / 3)],
)
def test_chat_sends_computed_arithmetic_to_model(
    auth_client: TestClient, conversation: Conversation, yandex: YandexStub, arithmetic: str, field: str, expected: float
) -> None:
    step = {
        "operation": "median",
        "metric_code": "turnover_rate",
        "enterprise_ids": "all",
        "date_from": "2026-09-01",
        "date_to": "2026-09-30",
    }
    plan = {"steps": [step | {"source": source} for source in ("actual", "plan")], "arithmetic": arithmetic}

    yandex.respond.side_effect = [model_tool(plan), model_text("Ответ модели")]
    path = f"/api/v1/conversations/{conversation.id}"
    question = auth_client.post(f"{path}/messages", json={"question": "Сравни показатели"}).json()
    answer = auth_client.get(path).json()["messages"][-1]
    results = calculated_data(yandex.requests[1])["results"]
    assert [row["value"] for row in results["steps"]] == [50 / 3, 12.5]
    assert results[field]["value"] == pytest.approx(expected)
    assert answer["content"] == "Ответ модели"
    assert answer["analysis_plan"][arithmetic] == [1, 2]
    assert answer["result_data"]["question_id"] == question["id"]
    assert answer["result_data"]["status"] == "completed"
    assert answer["result_data"][field]["value"] == pytest.approx(expected)


@pytest.mark.parametrize(
    ("metric", "values", "reply"),
    [
        ("turnover_rate", [100 / 3, 0], "Выше на Севере."),
        ("average_salary", [60000, 60000], "В сентябре значения равны у Севера и Юга."),
        ("voluntary_dismissal_share", [100, None], "По Югу нет значения для сравнения."),
    ],
)
def test_model_receives_values_for_each_candidate_and_interprets_them(
    auth_client: TestClient, conversation: Conversation, yandex: YandexStub, enterprises, metric: str, values: list, reply: str
) -> None:
    steps = [
        {"operation": "metric", "metric_code": code, "enterprise_id": enterprises[name], "date_from": start, "date_to": end}
        for code, start, end in [(metric, "2026-09-01", "2026-09-30"), ("average_salary", "2026-08-01", "2026-08-31")]
        for name in ("Север", "Юг")
    ]
    yandex.respond.side_effect = [model_tool({"steps": steps}), model_text(reply)]
    path = f"/api/v1/conversations/{conversation.id}"
    response = auth_client.post(f"{path}/messages", json={"question": "Где показатель выше и какая там зарплата за август?"})
    assert response.status_code == 202
    assert len(yandex.requests) == 2
    output = calculated_data(yandex.requests[1])
    assert output["enterprises"] == {str(key): name for name, key in enterprises.items()}
    data = output["results"]
    assert set(data) == {"steps", "status"}
    rows = data["steps"]
    assert all(set(row) == {"unit", "value", "status"} for row in rows)
    assert [row["value"] for row in rows] == values + [170000 / 3, 60000]
    assert data["status"] == ("partial" if None in values else "completed")
    answer = auth_client.get(path).json()["messages"][-1]
    assert answer["content"] == reply
    assert answer["result_data"]["question_id"] == response.json()["id"]
    assert answer["result_data"]["status"] == data["status"]
    assert answer["result_data"]["steps"] == [
        params | row for params, row in zip(answer["analysis_plan"]["steps"], rows, strict=True)
    ]


def test_each_chat_reuses_its_cloud_conversation_after_a_calculation(auth_client, yandex, enterprises, session):
    path = "/api/v1/conversations"
    first, period, follow_up = "Сколько сотрудников приняли на Севере?", "За сентябрь 2026", "А за октябрь?"
    step = {
        "operation": "metric",
        "enterprise_id": enterprises["Север"],
        "metric_code": "hires",
        "date_from": "2026-09-01",
        "date_to": "2026-09-30",
    }
    yandex.respond.side_effect = [
        model_text("За какой период?"),
        model_text("За какой период?"),
        model_tool({"steps": [step]}),
        model_text("В сентябре на Севере приняли одного сотрудника."),
        model_text("За какой период?"),
    ]
    own, other = (auth_client.post(path).json()["id"] for _ in range(2))
    assert not yandex.catalogs
    for chat_id, question in [(own, first), (other, "Другой чат"), (own, period), (own, follow_up)]:
        assert auth_client.post(f"{path}/{chat_id}/messages", json={"question": question}).status_code == 202
    own_cloud, other_cloud = yandex.catalogs
    data = calculated_data(yandex.requests[3])
    assert list(data["enterprises"].values()) == ["Север"] and data["results"]["value"] == 1
    requests = [(body["conversation"], body["input"]) for body in yandex.requests]
    assert requests[:3] == [(own_cloud, first), (other_cloud, "Другой чат"), (own_cloud, period)]
    assert len(requests) == 5 and requests[3][0] == own_cloud and requests[4] == (own_cloud, follow_up)
    session.expire_all()
    assert session.get(Conversation, own).yandex_conversation_id == own_cloud
    assert session.get(Conversation, other).yandex_conversation_id == other_cloud
    own_history = auth_client.get(f"{path}/{own}").json()
    assert "yandex_conversation_id" not in own_history
    assert own_history["messages"][-3]["result_data"]["value"] == 1


def test_existing_chat_uses_new_catalog_and_values_after_import(auth_client, authorized_user, conversation, yandex):
    path = f"/api/v1/conversations/{conversation.id}"
    yandex.respond.return_value = model_text("Какое предприятие вас интересует?")
    assert auth_client.post(f"{path}/messages", json={"question": "Какой план численности?"}).status_code == 202

    authorized_user.role = "admin"
    book = load_workbook(HR_DATA_TEMPLATE)
    structure, plans = book["Оргструктура"], book["Планы"]
    structure["A2"], structure["B2"], structure["C2"] = "Завод", "Промышленность", "Урал"
    plans["A2"], plans["C2"], plans["D2"], plans["E2"] = "Завод", "Численность на дату", "2026-09-01", 42
    file = BytesIO()
    book.save(file)
    response = auth_client.post("/api/v1/data/import", files={"file": ("data.xlsx", file.getvalue())})
    assert response.status_code == 200, response.text
    (enterprise,) = auth_client.get("/api/v1/enterprises").json()
    step = {
        "operation": "mean",
        "metric_code": "headcount",
        "source": "plan",
        "enterprise_ids": [enterprise["id"]],
        "date_from": "2026-09-01",
        "date_to": "2026-09-30",
    }
    yandex.respond.side_effect = [model_tool({"steps": [step]}), model_text("План завода — 42 человека.")]
    sent = auth_client.post(f"{path}/messages", json={"question": "Завод за сентябрь 2026 года"})
    assert sent.status_code == 202
    assert len(yandex.catalogs) == 1
    (update,) = yandex.saved_outputs
    catalog = json.loads(update["content"][0]["text"].splitlines()[-1])
    assert catalog["enterprises"] == {str(enterprise["id"]): "Завод"}
    assert calculated_data(yandex.requests[-1])["results"]["value"] == 42
    answer = auth_client.get(path).json()["messages"][-1]
    assert answer["result_data"]["value"] == 42
    assert answer["result_data"]["question_id"] == sent.json()["id"]


class ConcurrentTurns:
    def __init__(self):
        self.first_started = Event()
        self.second_lock_requested = Event()

    def observe_lock(self, conn, cursor, statement, params, context, many):
        if self.first_started.is_set() and "FOR UPDATE" in statement:
            self.second_lock_requested.set()

    def respond(self, body):
        if body["input"] == "Первый":
            self.first_started.set()
            assert self.second_lock_requested.wait(5)
        return model_text("Уточните период.")


@pytest.fixture
def concurrent_chat(db_engine):
    token = uuid4().hex
    with Session(db_engine) as setup, setup.begin():
        user = User(email=f"{token}@example.com", password_hash="unused", is_active=True)
        setup.add(user)
        setup.flush()
        user_id = user.id
        setup.add(AuthSession(token_hash=hash_token(token), user_id=user_id, expires_at=datetime.now(UTC) + timedelta(hours=1)))
        chat = Conversation(user_id=user_id)
        setup.add(chat)
        setup.flush()
        chat_id = chat.id

    turns = ConcurrentTurns()
    event.listen(db_engine, "before_cursor_execute", turns.observe_lock)
    yield chat_id, token, turns
    event.remove(db_engine, "before_cursor_execute", turns.observe_lock)
    with Session(db_engine) as cleanup, cleanup.begin():
        cleanup.execute(delete(Message).where(Message.conversation_id == chat_id))
        cleanup.execute(delete(Conversation).where(Conversation.id == chat_id))
        cleanup.execute(delete(User).where(User.id == user_id))


def test_simultaneous_first_messages_share_one_cloud_conversation(concurrent_chat, yandex):
    chat_id, token, turns = concurrent_chat
    yandex.respond.side_effect = turns.respond
    path = f"/api/v1/conversations/{chat_id}"
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as client, ThreadPoolExecutor(2) as pool:
        first = pool.submit(client.post, f"{path}/messages", json={"question": "Первый"})
        assert turns.first_started.wait(5)
        second = pool.submit(client.post, f"{path}/messages", json={"question": "Второй"})
        assert first.result().status_code == second.result().status_code == 202
        assert [m["content"] for m in client.get(path).json()["messages"]] == [
            "Первый",
            "Уточните период.",
            "Второй",
            "Уточните период.",
        ]
    (cloud_id,) = yandex.catalogs
    assert [(body["conversation"], body["input"]) for body in yandex.requests] == [(cloud_id, "Первый"), (cloud_id, "Второй")]


def test_failed_cloud_creation_can_be_retried_without_sending_the_question_twice(auth_client, monkeypatch, yandex):
    chat_id = auth_client.post("/api/v1/conversations").json()["id"]
    path = f"/api/v1/conversations/{chat_id}/messages"
    unavailable = Mock(return_value=httpx.Response(503))
    with monkeypatch.context() as patch:
        patch.setattr(httpx.HTTPTransport, "handle_request", unavailable)
        result = auth_client.post(path, json={"question": "Первый вопрос"}).json()
    assert result["result_data"] == {"error": "model_unavailable"}
    unavailable.assert_called_once()
    assert unavailable.call_args.args[0].url.path == "/v1/conversations"
    yandex.respond.return_value = model_text("За какой период?")
    assert auth_client.post(path, json={"question": "Новый вопрос"}).status_code == 202
    assert len(yandex.catalogs) == 1
    assert [body["input"] for body in yandex.requests] == ["Новый вопрос"]


@pytest.mark.parametrize(
    ("provider_status", "error", "expected_calls"),
    [(None, "model_unavailable", 1), (503, "model_unavailable", 1), (200, "model_unavailable", 1), (200, "invalid_plan", 2)],
)
def test_chat_saves_only_question_and_error_when_model_cannot_return_a_plan(
    auth_client: TestClient,
    conversation: Conversation,
    yandex: YandexStub,
    provider_status: int | None,
    error: str,
    expected_calls: int,
) -> None:

    if provider_status is None:
        yandex.respond.side_effect = httpx.ReadTimeout("Ошибка соединения")
    elif error == "invalid_plan":
        yandex.respond.side_effect = [model_tool({}), model_tool({})]
    else:
        yandex.respond.return_value = httpx.Response(provider_status, text="Служебное сообщение")
    path = f"/api/v1/conversations/{conversation.id}"
    response = auth_client.post(f"{path}/messages", json={"question": "Какая текучесть?"})

    assert response.status_code == 202
    assert len(yandex.requests) == expected_calls and len(yandex.catalogs) == 1
    assert [item["call_id"] for item in yandex.saved_outputs] == (["hr-1"] if error == "invalid_plan" else [])
    messages = auth_client.get(path).json()["messages"]
    assert len(messages) == 3
    saved = messages[-1]
    assert saved == response.json()
    assert saved["role"] == "user"
    assert saved["content"] == "Какая текучесть?"
    assert saved["analysis_plan"] is None
    assert saved["result_data"] == {"error": error}
