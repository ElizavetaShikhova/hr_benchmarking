from collections.abc import Callable, Iterator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database import engine, get_session
from backend.main import app
from backend.models import Conversation, Message


@pytest.fixture(autouse=True)
def disable_external_http(monkeypatch):
    def blocked(transport, request):
        pytest.fail(f"Тест попытался выполнить внешний запрос к {request.url.host}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    yield engine
    engine.dispose()


@pytest.fixture
def session(db_engine: Engine) -> Iterator[Session]:
    with db_engine.connect() as connection:
        connection.begin()
        with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
            yield session


@pytest.fixture
def client(session: Session, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(settings, "yandex_api_key", None)
    monkeypatch.setitem(app.dependency_overrides, get_session, lambda: session)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def create_sample_conversation(session: Session) -> Callable[..., Conversation]:
    def create(user_id: int | None = None) -> Conversation:
        conversation = Conversation(title="Сравнение предприятий", user_id=user_id)
        session.add(conversation)
        session.flush()
        question = "Какой показатель и за какой период сравнить?"
        session.add_all([
            Message(conversation_id=conversation.id, role="user", content="Сравни предприятия"),
            Message(conversation_id=conversation.id, role="assistant", content=question,
                    result_data={"status": "clarification_needed", "question": question}),
        ])
        session.flush()
        return conversation

    return create
