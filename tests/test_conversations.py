from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend import config
from backend.models import Conversation, Message, User


def test_create_conversation_is_persisted_and_has_empty_history(
    auth_client: TestClient, session: Session, authorized_user: User
) -> None:
    response = auth_client.post("/api/v1/conversations")
    assert response.status_code == 201
    conversation = response.json()
    assert conversation["title"] == "Новый диалог"
    assert datetime.fromisoformat(conversation["created_at"].replace("Z", "+00:00")).tzinfo is not None
    with Session(bind=session.connection(), join_transaction_mode="create_savepoint") as persisted_session:
        created = persisted_session.get(Conversation, conversation["id"])
        assert created.title == conversation["title"]
        assert created.user_id == authorized_user.id
    history = auth_client.get(f"/api/v1/conversations/{conversation['id']}")
    assert history.status_code == 200
    assert history.json() == conversation | {"messages": []}
    assert auth_client.get("/api/v1/conversations").json()[0] == conversation


def test_ownerless_conversation_is_hidden(auth_client: TestClient, legacy_conversation: Conversation) -> None:
    legacy_id = legacy_conversation.id
    response = auth_client.get("/api/v1/conversations")
    assert response.status_code == 200
    assert response.json() == []
    assert auth_client.get(f"/api/v1/conversations/{legacy_id}").status_code == 404


def test_history_keeps_message_order_and_results(auth_client: TestClient, session: Session, conversation: Conversation) -> None:
    first_question, answer = conversation.messages
    first_question.created_at = answer.created_at = datetime(2021, 1, 1, tzinfo=UTC)
    earlier_message = Message(
        conversation_id=conversation.id, role="user", content="Ранний вопрос", created_at=datetime(2020, 1, 1, tzinfo=UTC)
    )
    session.add(earlier_message)
    session.flush()
    session.expire(conversation, ["messages"])
    response = auth_client.get(f"/api/v1/conversations/{conversation.id}")
    assert response.status_code == 200
    messages = response.json()["messages"]
    assert [item["content"] for item in messages] == [
        "Ранний вопрос",
        "Сравни предприятия",
        "Какой показатель и за какой период сравнить?",
    ]
    assert [item["role"] for item in messages] == ["user", "user", "assistant"]
    assert messages[-1]["result_data"] == {
        "status": "clarification_needed",
        "question": "Какой показатель и за какой период сравнить?",
    }


def test_send_message_persists_question_and_updates_conversation_order(
    auth_client: TestClient, session: Session, conversation: Conversation
) -> None:
    conversation.updated_at = datetime(2020, 1, 1, tzinfo=UTC)
    session.flush()
    other = auth_client.post("/api/v1/conversations").json()
    session.get(Conversation, other["id"]).updated_at = datetime(2021, 1, 1, tzinfo=UTC)
    session.flush()
    assert auth_client.get("/api/v1/conversations").json()[0]["id"] != conversation.id
    question = "Сравни текучесть за сентябрь 2026 года"
    response = auth_client.post(f"/api/v1/conversations/{conversation.id}/messages", json={"question": question})
    assert response.status_code == 202
    message = response.json()
    assert message["conversation_id"] == conversation.id
    assert message["role"] == "user"
    assert message["content"] == question
    assert message["analysis_plan"] is None
    assert message["result_data"] is None
    assert "is_saved" not in message
    history = auth_client.get(f"/api/v1/conversations/{conversation.id}").json()
    assert len(history["messages"]) == 3
    assert history["messages"][-1] == message
    assert auth_client.get("/api/v1/conversations").json()[0]["id"] == conversation.id
    session.expire_all()
    assert session.get(Message, message["id"]).content == question


def test_unknown_ids_return_404_without_creating_messages(auth_client: TestClient, session: Session) -> None:
    before = session.scalar(select(func.count()).select_from(Message))
    requests = [
        ("GET", "/api/v1/conversations/-1", None, config.CONVERSATION_NOT_FOUND_MESSAGE),
        ("POST", "/api/v1/conversations/-1/messages", {"question": "Вопрос"}, config.CONVERSATION_NOT_FOUND_MESSAGE),
        ("GET", "/api/v1/enterprises/-1/departments", None, config.ENTERPRISE_NOT_FOUND_MESSAGE),
    ]
    for method, path, body, detail in requests:
        response = auth_client.request(method, path, json=body)
        assert response.status_code == 404
        assert response.json() == {"detail": detail}
    assert session.scalar(select(func.count()).select_from(Message)) == before


def test_invalid_requests_return_422_without_creating_messages(
    auth_client: TestClient, session: Session, conversation: Conversation
) -> None:
    before = session.scalar(select(func.count()).select_from(Message))
    for body in [{}, {"question": ""}, {"question": " \n\t"}, {"question": None}, {"question": 12}, {"question": "вопрос\x00"}]:
        response = auth_client.post(f"/api/v1/conversations/{conversation.id}/messages", json=body)
        assert response.status_code == 422
    assert auth_client.get("/api/v1/conversations/invalid").status_code == 422
    assert session.scalar(select(func.count()).select_from(Message)) == before
