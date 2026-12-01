import re
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from polyfactory.factories.sqlalchemy_factory import SQLAlchemyFactory
from polyfactory.fields import Ignore
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend import config
from backend.api.auth import hash_token
from backend.manage_users import add_user, set_access
from backend.models import (
    AuthSession, Conversation, Department, Dismissal, Employee, EmploymentHistory, Enterprise, HRMetricPlan,
    Message, Position, User,
)


class EnterpriseFactory(SQLAlchemyFactory[Enterprise]):
    __set_primary_key__ = False


class UserFactory(SQLAlchemyFactory[User]):
    __set_primary_key__ = False
    created_at = Ignore()


@pytest.fixture
def authorized_user(session: Session) -> User:
    user = UserFactory.build(email="fixture@example.com", password_hash="unused-by-session-fixture", is_active=True)
    session.add(user)
    session.flush()
    return user


@pytest.fixture
def auth_client(client: TestClient, session: Session, authorized_user: User) -> TestClient:
    token = "fixture-api-session"
    expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    session.add(AuthSession(token_hash=hash_token(token), user_id=authorized_user.id, expires_at=expires_at))
    session.flush()
    client.headers["Authorization"] = f"Bearer {token}"
    return client


@pytest.fixture
def conversation(create_sample_conversation: Callable[..., Conversation], authorized_user: User) -> Conversation:
    return create_sample_conversation(authorized_user.id)


def test_enterprises_and_departments_are_loaded_and_filtered(auth_client: TestClient) -> None:
    response = auth_client.get("/api/v1/enterprises")
    assert response.status_code == 200
    enterprises = response.json()
    assert [item["name"] for item in enterprises] == ["Север", "Юг"]
    expected = {"Север": ["Администрация", "Производство"], "Юг": ["Производство"]}
    department_ids = set()
    for enterprise in enterprises:
        name = enterprise["name"]
        response = auth_client.get(f"/api/v1/enterprises/{enterprise['id']}/departments")
        assert response.status_code == 200
        departments = response.json()
        assert [item["name"] for item in departments] == expected[name]
        department_ids.update(item["id"] for item in departments)
    assert len(department_ids) == 3


def test_existing_enterprise_without_departments_returns_empty_list(auth_client: TestClient, session: Session) -> None:
    enterprise = EnterpriseFactory.build(name="Без подразделений")
    session.add(enterprise)
    session.flush()
    response = auth_client.get(f"/api/v1/enterprises/{enterprise.id}/departments")
    assert response.status_code == 200
    assert response.json() == []


def test_metrics_returns_catalog_with_units(auth_client: TestClient) -> None:
    response = auth_client.get("/api/v1/metrics")
    assert response.status_code == 200
    metrics = {item["code"]: item for item in response.json()}
    assert len(response.json()) == 10
    assert len(metrics) == 10
    assert metrics["turnover_rate"] == {"code": "turnover_rate", "name": "Текучесть кадров", "unit": "%"}
    assert metrics["headcount"]["unit"] == "чел."
    assert metrics["average_salary"]["unit"] == "руб."


@pytest.mark.parametrize(("enterprise", "department", "expected"), [
    ("Север", None, (3.0, 1, 33.3333, 20.0, 13.3333)),
    ("Юг", None, (2.0, 0, 0.0, 5.0, -5.0)),
    ("Север", "Производство", (2.5, 1, 40.0, 25.0, 15.0)),
    ("Север", "Администрация", (0.5, 0, 0.0, None, None)),
], ids=["north", "south", "production", "administration"])
def test_turnover_compares_demo_values_with_the_plan_for_each_scope(
    auth_client: TestClient, enterprise: str, department: str | None,
    expected: tuple[float, int, float, float | None, float | None],
) -> None:
    enterprises = {item["name"]: item["id"] for item in auth_client.get("/api/v1/enterprises").json()}
    enterprise_id = enterprises[enterprise]
    params = {"enterprise_id": enterprise_id, "period": "2026-09-01"}
    if department is not None:
        departments = auth_client.get(f"/api/v1/enterprises/{enterprise_id}/departments").json()
        params["department_id"] = next(item["id"] for item in departments if item["name"] == department)
    response = auth_client.get("/api/v1/metrics/turnover", params=params)
    assert response.status_code == 200, response.text
    average, dismissals, turnover, plan, deviation = expected
    assert response.json() == {
        "status": "completed", "average_headcount": average, "dismissals": dismissals,
        "turnover_percent": turnover, "plan_percent": plan, "deviation_pp": deviation,
    }


def test_turnover_counts_both_month_boundaries_and_deduplicates_employee_days(auth_client: TestClient, session: Session) -> None:
    enterprise_id = session.scalar(select(Enterprise.id).order_by(Enterprise.id).limit(1))
    department = Department(enterprise_id=enterprise_id, name="Проверка границ периода")
    session.add(department)
    session.flush()
    position = Position(department_id=department.id, title="Инженер")
    session.add(position)
    session.flush()
    first_employee, second_employee = session.scalars(select(Employee.id).order_by(Employee.id).limit(2)).all()
    for employee_id, day, dismissed in [
        (first_employee, date(2028, 2, 1), True),
        (first_employee, date(2028, 2, 1), False),
        (second_employee, date(2028, 2, 29), True),
        (second_employee, date(2028, 3, 1), True),
    ]:
        employment = EmploymentHistory(
            employee_id=employee_id, position_id=position.id, start_date=day, end_date=day, employment_type="full_time",
        )
        session.add(employment)
        session.flush()
        if dismissed:
            session.add(Dismissal(employment_id=employment.id, dismissal_date=day, reason="Тест", voluntary=False))
    response = auth_client.get("/api/v1/metrics/turnover", params={
        "enterprise_id": enterprise_id, "department_id": department.id, "period": "2028-02-01",
    })
    assert response.status_code == 200, response.text
    assert response.json() == {
        "status": "completed", "average_headcount": 0.069, "dismissals": 2, "turnover_percent": 2900.0,
        "plan_percent": None, "deviation_pp": None,
    }


def test_turnover_with_no_employees_keeps_the_plan_but_has_no_rate(auth_client: TestClient, session: Session) -> None:
    enterprise_id = session.scalar(select(Enterprise.id).order_by(Enterprise.id).limit(1))
    session.add(HRMetricPlan(
        enterprise_id=enterprise_id, metric_code=config.TURNOVER_METRIC_CODE,
        period=date(2025, 8, 1), target_value=Decimal("0"),
    ))
    session.flush()
    response = auth_client.get("/api/v1/metrics/turnover", params={
        "enterprise_id": enterprise_id, "period": "2025-08-01",
    })
    assert response.status_code == 200, response.text
    assert response.json() == {
        "status": "insufficient_data", "average_headcount": 0.0, "dismissals": 0, "turnover_percent": None,
        "plan_percent": 0.0, "deviation_pp": None,
    }


def test_turnover_validates_the_month_and_department_ownership(auth_client: TestClient, session: Session) -> None:
    first, second = session.scalars(select(Enterprise.id).order_by(Enterprise.id)).all()
    department_id = session.scalar(select(Department.id).where(Department.enterprise_id == second).limit(1))
    response = auth_client.get("/api/v1/metrics/turnover", params={
        "enterprise_id": first, "department_id": department_id, "period": "2026-09-01",
    })
    assert response.status_code == 404
    response = auth_client.get("/api/v1/metrics/turnover", params={
        "enterprise_id": first, "period": "2026-09-02",
    })
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["query", "period"]


def test_create_conversation_is_persisted_and_has_empty_history(auth_client: TestClient, session: Session, authorized_user: User) -> None:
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
    assert history.json() == {**conversation, "messages": []}
    assert auth_client.get("/api/v1/conversations").json()[0] == conversation


def test_ownerless_conversation_is_hidden(auth_client: TestClient, create_sample_conversation: Callable[..., Conversation]) -> None:
    legacy_id = create_sample_conversation().id
    response = auth_client.get("/api/v1/conversations")
    assert response.status_code == 200
    assert response.json() == []
    assert auth_client.get(f"/api/v1/conversations/{legacy_id}").status_code == 404


def test_history_keeps_message_order_and_results(auth_client: TestClient, session: Session, conversation: Conversation) -> None:
    first_question, answer = conversation.messages
    first_question.created_at = answer.created_at = datetime(2021, 1, 1, tzinfo=timezone.utc)
    earlier_message = Message(conversation_id=conversation.id, role="user", content="Ранний вопрос",
                              created_at=datetime(2020, 1, 1, tzinfo=timezone.utc))
    session.add(earlier_message)
    session.flush()
    session.expire(conversation, ["messages"])
    response = auth_client.get(f"/api/v1/conversations/{conversation.id}")
    assert response.status_code == 200
    messages = response.json()["messages"]
    assert [item["content"] for item in messages] == [
        "Ранний вопрос", "Сравни предприятия", "Какой показатель и за какой период сравнить?",
    ]
    assert [item["role"] for item in messages] == ["user", "user", "assistant"]
    assert messages[-1]["result_data"] == {
        "status": "clarification_needed", "question": "Какой показатель и за какой период сравнить?",
    }


def test_send_message_persists_question_and_updates_conversation_order(auth_client: TestClient, session: Session, conversation: Conversation) -> None:
    conversation.updated_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    session.flush()
    other = auth_client.post("/api/v1/conversations").json()
    session.get(Conversation, other["id"]).updated_at = datetime(2021, 1, 1, tzinfo=timezone.utc)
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
    assert not message["is_saved"]
    history = auth_client.get(f"/api/v1/conversations/{conversation.id}").json()
    assert len(history["messages"]) == 3
    assert history["messages"][-1] == message
    assert auth_client.get("/api/v1/conversations").json()[0]["id"] == conversation.id
    session.expire_all()
    assert session.get(Message, message["id"]).content == question


def test_saved_flag_is_persisted_without_changing_analysis_or_history_order(auth_client: TestClient, session: Session, conversation: Conversation) -> None:
    message = session.scalars(select(Message).where(Message.role == "assistant")).one()
    original_updated_at = conversation.updated_at
    original_result = message.result_data
    for saved in [True, False]:
        response = auth_client.patch(f"/api/v1/messages/{message.id}", json={"is_saved": saved})
        assert response.status_code == 200
        assert response.json()["is_saved"] == saved
        assert response.json()["result_data"] == original_result
        session.expire_all()
        assert session.get(Message, message.id).is_saved == saved
        assert session.get(Conversation, conversation.id).updated_at == original_updated_at
        history = auth_client.get(f"/api/v1/conversations/{conversation.id}").json()
        assert history["messages"][-1]["is_saved"] == saved


def test_unknown_ids_return_404_without_creating_messages(auth_client: TestClient, session: Session) -> None:
    before = session.scalar(select(func.count()).select_from(Message))
    requests = [
        ("GET", "/api/v1/conversations/-1", None, config.CONVERSATION_NOT_FOUND_MESSAGE),
        ("POST", "/api/v1/conversations/-1/messages", {"question": "Вопрос"},
         config.CONVERSATION_NOT_FOUND_MESSAGE),
        ("PATCH", "/api/v1/messages/-1", {"is_saved": True}, config.MESSAGE_NOT_FOUND_MESSAGE),
        ("GET", "/api/v1/enterprises/-1/departments", None, config.ENTERPRISE_NOT_FOUND_MESSAGE),
    ]
    for method, path, body, detail in requests:
        response = auth_client.request(method, path, json=body)
        assert response.status_code == 404
        assert response.json() == {"detail": detail}
    assert session.scalar(select(func.count()).select_from(Message)) == before


def test_invalid_requests_return_422_without_creating_messages(auth_client: TestClient, session: Session, conversation: Conversation) -> None:
    before = session.scalar(select(func.count()).select_from(Message))
    for body in [{}, {"question": ""}, {"question": " \n\t"}, {"question": None}, {"question": 12}]:
        response = auth_client.post(f"/api/v1/conversations/{conversation.id}/messages", json=body)
        assert response.status_code == 422
    assert auth_client.patch("/api/v1/messages/-1", json={}).status_code == 422
    assert auth_client.get("/api/v1/conversations/invalid").status_code == 422
    assert session.scalar(select(func.count()).select_from(Message)) == before


class TestAuth:
    password = "test account passphrase"

    def login(self, client: TestClient, email: str) -> dict[str, str]:
        response = client.post("/api/v1/auth/login", json={"email": email, "password": self.password})
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        token = response.json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    def test_only_active_accounts_can_log_in_and_use_sessions(self, client: TestClient, session: Session) -> None:
        email = "owner@example.com"
        credentials = {"email": email, "password": self.password}
        for path in ["/api/v1/conversations", "/api/v1/metrics", "/api/v1/auth/me"]:
            response = client.get(path)
            assert response.status_code == 401
            assert response.headers["WWW-Authenticate"] == "Bearer"
        assert client.post("/api/v1/auth/register", json=credentials).status_code == 404
        assert client.post("/api/v1/auth/login", json=credentials).status_code == 401

        user_id = add_user(session, email, self.password)
        assert user_id is not None
        assert session.get(User, user_id).password_hash.startswith("$argon2id$")
        wrong_credentials = {**credentials, "password": "incorrect test password"}
        assert client.post("/api/v1/auth/login", json=wrong_credentials).status_code == 401
        headers = self.login(client, "OWNER@EXAMPLE.COM")
        token = headers["Authorization"].split()[1]
        stored_hash = session.scalar(select(AuthSession.token_hash).where(AuthSession.user_id == user_id))
        assert re.search(r"^[0-9a-f]{64}$", stored_hash)
        assert stored_hash != token
        profile = client.get("/api/v1/auth/me", headers=headers).json()
        assert set(profile) == {"id", "email", "created_at"}
        assert profile["email"] == email

        set_access(session, email, False)
        assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
        assert client.post("/api/v1/auth/login", json=credentials).status_code == 401
        set_access(session, email, True)
        assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
        assert self.login(client, email) != headers

    def test_conversation_history_is_private_and_persists_across_sessions(self, client: TestClient, session: Session) -> None:
        owner_email = "owner@example.com"
        other_email = "other@example.org"
        add_user(session, owner_email, self.password)
        add_user(session, other_email, self.password)
        owner = self.login(client, owner_email)
        other = self.login(client, other_email)

        response = client.post("/api/v1/conversations", headers=owner)
        assert response.status_code == 201
        path = f"/api/v1/conversations/{response.json()['id']}"
        question = {"question": "Мой вопрос"}
        response = client.post(f"{path}/messages", json=question, headers=owner)
        assert response.status_code == 202
        message = response.json()

        assert client.get("/api/v1/conversations", headers=other).json() == []
        assert client.get(path, headers=other).status_code == 404
        assert client.post(f"{path}/messages", json=question, headers=other).status_code == 404
        message_path = f"/api/v1/messages/{message['id']}"
        assert client.patch(message_path, json={"is_saved": True}, headers=other).status_code == 404

        assert client.post("/api/v1/auth/logout", headers=owner).status_code == 204
        assert client.get(path, headers=owner).status_code == 401
        new_session = self.login(client, owner_email)
        assert client.get(path, headers=new_session).json()["messages"] == [message]

    def test_expired_sessions_and_validation_errors(self, client: TestClient, session: Session) -> None:
        email = "owner@example.com"
        user_id = add_user(session, email, self.password)
        headers = self.login(client, email)
        auth_session = session.scalars(select(AuthSession).where(AuthSession.user_id == user_id)).one()
        auth_session.expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
        session.flush()
        assert client.get("/api/v1/auth/me", headers=headers).status_code == 401

        for request in (
            {"json": {"password": self.password}},
            {"content": f'{{"password": "{self.password}",', "headers": {"Content-Type": "application/json"}},
        ):
            response = client.post("/api/v1/auth/login", **request)
            assert response.status_code == 422
            assert self.password not in response.text
