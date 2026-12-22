from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from unittest.mock import create_autospec

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from backend.api.auth import hash_token
from backend.config import settings
from backend.database import engine, get_session
from backend.main import app
from backend.models import AuthSession, Conversation, Message, User


@pytest.fixture(scope="session")
def hr_template() -> Path:
    return files("backend.templates").joinpath("hr_data_template.xlsx")


def block_external_request(transport, request):
    pytest.fail(f"Тест попытался выполнить внешний запрос к {request.url.host}")


@pytest.fixture(autouse=True)
def disable_external_http(monkeypatch):
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", block_external_request)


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
    monkeypatch.setitem(app.dependency_overrides, get_session, create_autospec(get_session, return_value=session))
    with TestClient(app) as client:
        yield client


@pytest.fixture
def authorized_user(session: Session) -> User:
    user = User(email="fixture@example.com", password_hash="unused-by-session-fixture")
    session.add(user)
    session.flush()
    return user


@pytest.fixture
def auth_client(client: TestClient, session: Session, authorized_user: User) -> TestClient:
    token = "fixture-api-session"
    expires_at = datetime.now(UTC) + timedelta(hours=1)
    session.add(AuthSession(token_hash=hash_token(token), user_id=authorized_user.id, expires_at=expires_at))
    session.flush()
    client.headers["Authorization"] = f"Bearer {token}"
    return client


@pytest.fixture
def legacy_conversation(session: Session) -> Conversation:
    conversation = Conversation(title="Сравнение предприятий")
    session.add(conversation)
    session.flush()
    question = "Какой показатель и за какой период сравнить?"
    session.add_all(
        [
            Message(conversation_id=conversation.id, role="user", content="Сравни предприятия"),
            Message(
                conversation_id=conversation.id,
                role="assistant",
                content=question,
                result_data={"status": "clarification_needed", "question": question},
            ),
        ]
    )
    session.flush()
    return conversation


@pytest.fixture
def conversation(session: Session, legacy_conversation: Conversation, authorized_user: User) -> Conversation:
    legacy_conversation.user_id = authorized_user.id
    session.flush()
    return legacy_conversation
