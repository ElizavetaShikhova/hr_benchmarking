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
    Absence, AuthSession, Conversation, Department, Dismissal, Employee, EmploymentHistory, Enterprise, HRMetricPlan,
    Message, Position, SalaryHistory, User,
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


def test_metric_values_match_the_control_dataset(auth_client: TestClient) -> None:
    enterprises = {item["name"]: item["id"] for item in auth_client.get("/api/v1/enterprises").json()}
    params = {"date_from": "2026-09-01", "date_to": "2026-09-30"}
    for code, north, south in [
        ("headcount", 3, 2), ("average_headcount", 3, 2), ("hires", 1, 0), ("dismissals", 1, 0),
        ("turnover_rate", 33.3333, 0), ("voluntary_dismissal_share", 100, None),
        ("average_salary", 60000, 60000), ("salary_change", 3333.33, 0),
        ("absence_rate", 7.5758, 4.5455), ("average_tenure", 0.7319, 1.0787),
    ]:
        for enterprise, value in [("Север", north), ("Юг", south)]:
            query = {**params, "enterprise_id": enterprises[enterprise]}
            if code == "salary_change":
                query.update(comparison_date_from="2026-08-01", comparison_date_to="2026-08-31")
            response = auth_client.get(f"/api/v1/metrics/{code}", params=query)
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["metric_code"] == code
            assert result["value"] == value
            assert result["status"] == ("insufficient_data" if value is None else "completed")


def test_metrics_are_scoped_to_departments(auth_client: TestClient, session: Session) -> None:
    north = session.scalars(select(Enterprise).where(Enterprise.name == "Север")).one()
    departments = {department.name: department.id for department in session.scalars(
        select(Department).where(Department.enterprise_id == north.id)
    )}
    params = {"enterprise_id": north.id, "date_from": "2026-09-01", "date_to": "2026-09-30"}
    for department, code, value in [
        ("Производство", "average_headcount", 2.5), ("Производство", "average_salary", 66000),
        ("Производство", "absence_rate", 9.0909), ("Администрация", "hires", 0),
        ("Администрация", "average_salary", 30000), ("Администрация", "average_tenure", 1.0787),
        ("Производство", "turnover_rate", 40.0), ("Администрация", "turnover_rate", 0.0),
    ]:
        query = {**params, "department_id": departments[department]}
        response = auth_client.get(f"/api/v1/metrics/{code}", params=query)
        assert response.status_code == 200, response.text
        assert response.json()["value"] == value


def test_metrics_validate_ranges_and_report_insufficient_data(auth_client: TestClient, session: Session) -> None:
    north = session.scalars(select(Enterprise).where(Enterprise.name == "Север")).one()
    south = session.scalars(select(Enterprise).where(Enterprise.name == "Юг")).one()
    foreign_department = session.scalar(select(Department.id).where(Department.enterprise_id == south.id))
    params = {"enterprise_id": north.id, "date_to": "2026-09-05"}
    for code, extra, status_code in [
        ("unknown", {}, 404), ("headcount", {"department_id": foreign_department}, 404),
        ("hires", {"date_from": "2026-09-06"}, 422), ("salary_change", {}, 422),
        ("salary_change", {"comparison_date_from": "2026-08-01"}, 422),
        ("salary_change", {"comparison_date_from": "2026-08-31", "comparison_date_to": "2026-08-01"}, 422),
    ]:
        response = auth_client.get(f"/api/v1/metrics/{code}", params={**params, **extra})
        assert response.status_code == status_code, response.text

    response = auth_client.get("/api/v1/metrics/absence_rate", params=params)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "insufficient_data"
    assert response.json()["value"] is None


def test_statistics_aggregates_catalog_metrics_for_selected_enterprises(auth_client: TestClient, session: Session) -> None:
    enterprises = {item["name"]: item["id"] for item in auth_client.get("/api/v1/enterprises").json()}
    north, south = enterprises["Север"], enterprises["Юг"]
    empty = Enterprise(name="Без сотрудников", industry="Тест", region="Тест")
    session.add(empty)
    session.flush()
    query = {"metric_code": "headcount", "enterprise_ids": [south, north, empty.id, north], "date_to": "2026-09-30"}
    for operation, expected in [("mean", 1.6667), ("median", 2), ("min", 0), ("max", 3), ("sum", 5), ("count", 3)]:
        response = auth_client.post(f"/api/v1/statistics/{operation}", json=query)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["value"] == expected
        assert result["enterprise_ids"] == sorted([north, south, empty.id])
        assert result["date_from"] == query["date_to"]
        assert (result["observation_unit"], result["sample_size"], result["missing_count"]) == ("enterprise", 3, 0)
    response = auth_client.post("/api/v1/statistics/mean", json={**query, "enterprise_ids": north})
    assert response.status_code == 200, response.text
    assert response.json()["value"] == 3


def test_statistics_uses_employee_days_for_pooled_salary(auth_client: TestClient, session: Session) -> None:
    query = {"enterprise_ids": "all", "date_from": "2026-08-01", "date_to": "2026-08-31"}
    for code, expected in [("salary", (58000, "employee_day", 155)), ("average_salary", (58333.33, "enterprise", 2))]:
        response = auth_client.post("/api/v1/statistics/mean", json={**query, "metric_code": code})
        assert response.status_code == 200, response.text
        result = response.json()
        assert (result["value"], result["observation_unit"], result["sample_size"]) == expected
        assert result["missing_count"] == 0
    north = session.scalars(select(Enterprise.id).where(Enterprise.name == "Север")).one()
    response = auth_client.post("/api/v1/statistics/median", json={**query, "enterprise_ids": north, "metric_code": "salary"})
    assert response.status_code == 200, response.text
    assert (response.json()["value"], response.json()["sample_size"]) == (60000, 93)


def test_statistics_reads_monthly_plans_and_reports_missing_observations(auth_client: TestClient, session: Session) -> None:
    query = {
        "metric_code": "turnover_rate", "source": "plan", "enterprise_ids": "all",
        "date_from": "2026-09-12", "date_to": "2026-10-03",
    }
    response = auth_client.post("/api/v1/statistics/median", json=query)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["value"] == 12.5
    assert (result["observation_unit"], result["sample_size"], result["missing_count"]) == ("enterprise_month", 2, 2)

    enterprises = dict(session.execute(select(Enterprise.name, Enterprise.id)).all())
    session.add_all([
        HRMetricPlan(enterprise_id=enterprises["Север"], metric_code="headcount",
                     period=date(2026, 9, 1), target_value=Decimal("9")),
        HRMetricPlan(enterprise_id=enterprises["Юг"], metric_code="headcount",
                     period=date(2026, 9, 1), target_value=Decimal("NaN")),
    ])
    session.flush()
    response = auth_client.post("/api/v1/statistics/median", json={**query, "metric_code": "headcount"})
    assert response.status_code == 200, response.text
    assert response.json()["value"] == 9
    assert response.json()["sample_size"] == 1
    assert response.json()["missing_count"] == 3

    response = auth_client.post("/api/v1/statistics/median", json={
        **query, "date_from": "2026-10-01", "date_to": "2026-10-31",
    })
    assert response.status_code == 200, response.text
    result = response.json()
    assert (result["status"], result["value"], result["sample_size"], result["missing_count"]) == ("insufficient_data", None, 0, 2)


def test_statistics_rejects_invalid_parameters(auth_client: TestClient) -> None:
    query = {"metric_code": "headcount", "enterprise_ids": "all", "date_to": "2026-09-01"}
    for updates, status_code in [
        ({"metric_code": "unknown"}, 422), ({"enterprise_ids": []}, 422),
        ({"enterprise_ids": [999999]}, 404), ({"date_from": "2026-09-02"}, 422),
        ({"metric_code": "salary_change"}, 422), ({"metric_code": "salary", "source": "plan"}, 422),
    ]:
        response = auth_client.post("/api/v1/statistics/mean", json={**query, **updates})
        assert response.status_code == status_code, response.text
    assert auth_client.post("/api/v1/statistics/unknown", json=query).status_code == 422


def test_rehire_after_dismissal_counts_as_a_hire_and_restarts_tenure(auth_client: TestClient, session: Session) -> None:
    employment = session.scalars(select(EmploymentHistory).join(Dismissal)).one()
    session.add(EmploymentHistory(employee_id=employment.employee_id, position_id=employment.position_id,
                                  start_date=date(2026, 9, 16), employment_type="full_time"))
    session.flush()
    north = session.scalars(select(Enterprise).where(Enterprise.name == "Север")).one()
    params = {"enterprise_id": north.id, "date_from": "2026-09-01", "date_to": "2026-09-30"}
    for code, value in [("hires", 2), ("average_tenure", 0.5585)]:
        response = auth_client.get(f"/api/v1/metrics/{code}", params=params)
        assert response.status_code == 200, response.text
        assert response.json()["value"] == value


def test_overlapping_salary_and_absence_records_and_incomplete_pay(auth_client: TestClient, session: Session) -> None:
    employment = session.scalars(
        select(EmploymentHistory).join(SalaryHistory).where(SalaryHistory.salary == Decimal("90000"))
    ).one()
    day = date(2026, 9, 7)
    session.add_all([
        SalaryHistory(employment_id=employment.id, effective_from=day, effective_to=day, salary=Decimal("120000")),
        Absence(employee_id=employment.employee_id, start_date=day, end_date=day, absence_type="vacation"),
    ])
    session.flush()
    north = session.scalars(select(Enterprise).where(Enterprise.name == "Север")).one()
    params = {"enterprise_id": north.id, "date_to": day.isoformat()}
    for code, value in [("average_salary", 70000), ("absence_rate", 33.3333)]:
        response = auth_client.get(f"/api/v1/metrics/{code}", params=params)
        assert response.status_code == 200, response.text
        assert response.json()["value"] == value

    session.add(EmploymentHistory(
        employee_id=employment.employee_id, position_id=employment.position_id,
        start_date=day, end_date=day, employment_type="part_time",
    ))
    session.flush()
    salary = auth_client.get("/api/v1/metrics/average_salary", params=params)
    assert salary.status_code == 200, salary.text
    assert salary.json()["status"] == "insufficient_data"
    assert salary.json()["value"] is None
    absence = auth_client.get("/api/v1/metrics/absence_rate", params=params)
    assert absence.status_code == 200, absence.text
    assert absence.json()["value"] == 33.3333


def test_nan_salary_is_treated_as_missing(auth_client: TestClient, session: Session) -> None:
    enterprise_id = session.scalars(select(Enterprise.id).where(Enterprise.name == "Север")).one()
    salary = session.scalars(select(SalaryHistory).where(SalaryHistory.salary == Decimal("90000"))).one()
    session.add(SalaryHistory(
        employment_id=salary.employment_id, effective_from=date(2026, 9, 7), salary=Decimal("NaN"),
    ))
    session.flush()
    params = {"enterprise_id": enterprise_id, "date_to": "2026-09-07"}
    result = auth_client.get("/api/v1/metrics/average_salary", params=params)
    assert result.status_code == 200, result.text
    assert (result.json()["status"], result.json()["value"]) == ("insufficient_data", None)
    result = auth_client.get("/api/v1/metrics/salary_change", params={
        **params, "comparison_date_from": "2026-08-31", "comparison_date_to": "2026-08-31",
    })
    assert result.status_code == 200, result.text
    assert (result.json()["status"], result.json()["value"]) == ("insufficient_data", None)


def test_turnover_counts_both_period_boundaries_and_deduplicates_employee_days(auth_client: TestClient, session: Session) -> None:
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
    response = auth_client.get("/api/v1/metrics/turnover_rate", params={
        "enterprise_id": enterprise_id, "department_id": department.id,
        "date_from": "2028-02-01", "date_to": "2028-02-29",
    })
    assert response.status_code == 200, response.text
    assert (response.json()["status"], response.json()["value"]) == ("completed", 2900.0)


def test_turnover_with_no_employees_returns_insufficient_data(auth_client: TestClient, session: Session) -> None:
    enterprise_id = session.scalar(select(Enterprise.id).order_by(Enterprise.id).limit(1))
    response = auth_client.get("/api/v1/metrics/turnover_rate", params={
        "enterprise_id": enterprise_id, "date_from": "2025-08-01", "date_to": "2025-08-31",
    })
    assert response.status_code == 200, response.text
    assert (response.json()["status"], response.json()["value"]) == ("insufficient_data", None)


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
        ("POST", "/api/v1/conversations/-1/messages", {"question": "Вопрос"},
         config.CONVERSATION_NOT_FOUND_MESSAGE),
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
