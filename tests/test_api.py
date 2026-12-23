from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models import (
    Absence,
    Department,
    Dismissal,
    Employee,
    EmploymentHistory,
    Enterprise,
    HRMetricPlan,
    Position,
    SalaryHistory,
)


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
    enterprise = Enterprise(name="Без подразделений", industry="Тест", region="Тест")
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
        ("headcount", 3, 2),
        ("average_headcount", 3, 2),
        ("hires", 1, 0),
        ("dismissals", 1, 0),
        ("turnover_rate", 100 / 3, 0),
        ("voluntary_dismissal_share", 100, None),
        ("average_salary", 60000, 60000),
        ("salary_change", 10000 / 3, 0),
        ("absence_rate", 500 / 66, 200 / 44),
        ("average_tenure", (394 + 14 + 394) / 3 / 365.25, 394 / 365.25),
    ]:
        for enterprise, value in [("Север", north), ("Юг", south)]:
            query = params | {"enterprise_id": enterprises[enterprise]}
            if code == "salary_change":
                query.update(comparison_date_from="2026-08-01", comparison_date_to="2026-08-31")
            response = auth_client.get(f"/api/v1/metrics/{code}", params=query)
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["metric_code"] == code
            assert result["value"] == (pytest.approx(value, rel=1e-14) if value is not None else None)
            if value is not None:
                assert isinstance(result["value"], float)
            assert result["status"] == ("insufficient_data" if value is None else "completed")


def test_metrics_are_scoped_to_departments(auth_client: TestClient, session: Session) -> None:
    north = session.scalars(select(Enterprise).where(Enterprise.name == "Север")).one()
    departments = {
        department.name: department.id
        for department in session.scalars(select(Department).where(Department.enterprise_id == north.id))
    }
    params = {"enterprise_id": north.id, "date_from": "2026-09-01", "date_to": "2026-09-30"}
    for department, code, value in [
        ("Производство", "average_headcount", 2.5),
        ("Производство", "average_salary", 66000),
        ("Производство", "absence_rate", 500 / 55),
        ("Администрация", "hires", 0),
        ("Администрация", "average_salary", 30000),
        ("Администрация", "average_tenure", 394 / 365.25),
        ("Производство", "turnover_rate", 40.0),
        ("Администрация", "turnover_rate", 0.0),
    ]:
        query = params | {"department_id": departments[department]}
        response = auth_client.get(f"/api/v1/metrics/{code}", params=query)
        assert response.status_code == 200, response.text
        assert response.json()["value"] == value


def test_metrics_validate_ranges_and_report_insufficient_data(auth_client: TestClient, session: Session) -> None:
    north = session.scalars(select(Enterprise).where(Enterprise.name == "Север")).one()
    south = session.scalars(select(Enterprise).where(Enterprise.name == "Юг")).one()
    foreign_department = session.scalar(select(Department.id).where(Department.enterprise_id == south.id))
    params = {"enterprise_id": north.id, "date_to": "2026-09-05"}
    for code, extra, status_code in [
        ("unknown", {}, 404),
        ("headcount", {"department_id": foreign_department}, 404),
        ("hires", {"date_from": "2026-09-06"}, 422),
        ("salary_change", {"comparison_date_from": "2026-08-01"}, 422),
        ("salary_change", {"comparison_date_from": "2026-08-31", "comparison_date_to": "2026-08-01"}, 422),
    ]:
        response = auth_client.get(f"/api/v1/metrics/{code}", params=params | extra)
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
    for operation, expected in [("mean", 5 / 3), ("median", 2), ("min", 0), ("max", 3), ("sum", 5), ("count", 3)]:
        response = auth_client.post(f"/api/v1/statistics/{operation}", json=query)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["value"] == expected
        assert isinstance(result["value"], float)
        assert result["unit"] == ("наблюдений" if operation == "count" else "чел.")
        assert result["enterprise_ids"] == sorted([north, south, empty.id])
        assert result["date_from"] == query["date_to"]
        assert (result["observation_unit"], result["sample_size"], result["missing_count"]) == ("enterprise", 3, 0)
    response = auth_client.post("/api/v1/statistics/mean", json=query | {"enterprise_ids": north})
    assert response.status_code == 200, response.text
    assert response.json()["value"] == 3


def test_statistics_uses_employee_days_for_pooled_salary(auth_client: TestClient, session: Session) -> None:
    query = {"enterprise_ids": "all", "date_from": "2026-08-01", "date_to": "2026-08-31"}
    for code, expected in [("salary", (58000, "employee_day", 155)), ("average_salary", (175000 / 3, "enterprise", 2))]:
        response = auth_client.post("/api/v1/statistics/mean", json=query | {"metric_code": code})
        assert response.status_code == 200, response.text
        result = response.json()
        assert (result["value"], result["observation_unit"], result["sample_size"]) == expected
        assert result["missing_count"] == 0
    north = session.scalars(select(Enterprise.id).where(Enterprise.name == "Север")).one()
    response = auth_client.post("/api/v1/statistics/median", json=query | {"enterprise_ids": north, "metric_code": "salary"})
    assert response.status_code == 200, response.text
    assert (response.json()["value"], response.json()["sample_size"]) == (60000, 93)


def test_statistics_reads_monthly_plans_and_reports_missing_observations(auth_client: TestClient, session: Session) -> None:
    query = {
        "metric_code": "turnover_rate",
        "source": "plan",
        "enterprise_ids": "all",
        "date_from": "2026-09-12",
        "date_to": "2026-10-03",
    }
    response = auth_client.post("/api/v1/statistics/median", json=query)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["value"] == 12.5
    assert (result["observation_unit"], result["sample_size"], result["missing_count"]) == ("enterprise_month", 2, 2)

    enterprises = dict(session.execute(select(Enterprise.name, Enterprise.id)).all())
    session.add_all(
        [
            HRMetricPlan(
                enterprise_id=enterprises["Север"], metric_code="headcount", period=date(2026, 9, 1), target_value=Decimal("9")
            ),
            HRMetricPlan(
                enterprise_id=enterprises["Юг"], metric_code="headcount", period=date(2026, 9, 1), target_value=Decimal("NaN")
            ),
        ]
    )
    session.flush()
    response = auth_client.post("/api/v1/statistics/median", json=query | {"metric_code": "headcount"})
    assert response.status_code == 200, response.text
    assert response.json()["value"] == 9
    assert response.json()["sample_size"] == 1
    assert response.json()["missing_count"] == 3

    response = auth_client.post("/api/v1/statistics/median", json=query | {"date_from": "2026-10-01", "date_to": "2026-10-31"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert (result["status"], result["value"], result["sample_size"], result["missing_count"]) == (
        "insufficient_data",
        None,
        0,
        2,
    )


def test_statistics_rejects_invalid_parameters(auth_client: TestClient) -> None:
    query = {"metric_code": "headcount", "enterprise_ids": "all", "date_to": "2026-09-01"}
    for updates, status_code in [
        ({"metric_code": "unknown"}, 422),
        ({"enterprise_ids": []}, 422),
        ({"enterprise_ids": [999999]}, 404),
        ({"date_from": "2026-09-02"}, 422),
        ({"metric_code": "salary", "source": "plan"}, 422),
    ]:
        response = auth_client.post("/api/v1/statistics/mean", json=query | updates)
        assert response.status_code == status_code, response.text
    assert auth_client.post("/api/v1/statistics/unknown", json=query).status_code == 422


def test_missing_salary_comparison_yields_no_value(auth_client: TestClient) -> None:
    enterprise = auth_client.get("/api/v1/enterprises").json()[0]["id"]
    dates = {"date_from": "2026-09-01", "date_to": "2026-09-30"}
    metric = auth_client.get("/api/v1/metrics/salary_change", params={"enterprise_id": enterprise} | dates)
    mean = auth_client.post(
        "/api/v1/statistics/mean", json={"enterprise_ids": [enterprise], "metric_code": "salary_change"} | dates
    )
    for response in (metric, mean):
        assert response.status_code == 200
        assert response.json()["value"] is None
        assert response.json()["status"] == "insufficient_data"


def test_rehire_after_dismissal_counts_as_a_hire_and_restarts_tenure(auth_client: TestClient, session: Session) -> None:
    employment = session.scalars(select(EmploymentHistory).join(Dismissal)).one()
    session.add(
        EmploymentHistory(
            employee_id=employment.employee_id,
            position_id=employment.position_id,
            start_date=date(2026, 9, 16),
            employment_type="full_time",
        )
    )
    session.flush()
    north = session.scalars(select(Enterprise).where(Enterprise.name == "Север")).one()
    params = {"enterprise_id": north.id, "date_from": "2026-09-01", "date_to": "2026-09-30"}
    for code, value in [("hires", 2), ("average_tenure", (394 + 14 + 394 + 14) / 4 / 365.25)]:
        response = auth_client.get(f"/api/v1/metrics/{code}", params=params)
        assert response.status_code == 200, response.text
        assert response.json()["value"] == value


def test_overlapping_salary_and_absence_records_and_incomplete_pay(auth_client: TestClient, session: Session) -> None:
    employment = session.scalars(
        select(EmploymentHistory).join(SalaryHistory).where(SalaryHistory.salary == Decimal("90000"))
    ).one()
    day = date(2026, 9, 7)
    session.add_all(
        [
            SalaryHistory(employment_id=employment.id, effective_from=day, effective_to=day, salary=Decimal("120000")),
            Absence(employee_id=employment.employee_id, start_date=day, end_date=day, absence_type="vacation"),
        ]
    )
    session.flush()
    north = session.scalars(select(Enterprise).where(Enterprise.name == "Север")).one()
    params = {"enterprise_id": north.id, "date_to": day.isoformat()}
    for code, value in [("average_salary", 70000), ("absence_rate", 100 / 3)]:
        response = auth_client.get(f"/api/v1/metrics/{code}", params=params)
        assert response.status_code == 200, response.text
        assert response.json()["value"] == value

    session.add(
        EmploymentHistory(
            employee_id=employment.employee_id,
            position_id=employment.position_id,
            start_date=day,
            end_date=day,
            employment_type="part_time",
        )
    )
    session.flush()
    salary = auth_client.get("/api/v1/metrics/average_salary", params=params)
    assert salary.status_code == 200, salary.text
    assert salary.json()["status"] == "insufficient_data"
    assert salary.json()["value"] is None
    absence = auth_client.get("/api/v1/metrics/absence_rate", params=params)
    assert absence.status_code == 200, absence.text
    assert absence.json()["value"] == 100 / 3


def test_nan_salary_is_treated_as_missing(auth_client: TestClient, session: Session) -> None:
    enterprise_id = session.scalars(select(Enterprise.id).where(Enterprise.name == "Север")).one()
    salary = session.scalars(select(SalaryHistory).where(SalaryHistory.salary == Decimal("90000"))).one()
    session.add(SalaryHistory(employment_id=salary.employment_id, effective_from=date(2026, 9, 7), salary=Decimal("NaN")))
    session.flush()
    params = {"enterprise_id": enterprise_id, "date_to": "2026-09-07"}
    result = auth_client.get("/api/v1/metrics/average_salary", params=params)
    assert result.status_code == 200, result.text
    assert (result.json()["status"], result.json()["value"]) == ("insufficient_data", None)
    result = auth_client.get(
        "/api/v1/metrics/salary_change",
        params=params | {"comparison_date_from": "2026-08-31", "comparison_date_to": "2026-08-31"},
    )
    assert result.status_code == 200, result.text
    assert (result.json()["status"], result.json()["value"]) == ("insufficient_data", None)


def test_turnover_counts_both_period_boundaries_and_deduplicates_employee_days(
    auth_client: TestClient, session: Session
) -> None:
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
            employee_id=employee_id, position_id=position.id, start_date=day, end_date=day, employment_type="full_time"
        )
        session.add(employment)
        session.flush()
        if dismissed:
            session.add(Dismissal(employment_id=employment.id, dismissal_date=day, reason="Тест", voluntary=False))
    response = auth_client.get(
        "/api/v1/metrics/turnover_rate",
        params={
            "enterprise_id": enterprise_id,
            "department_id": department.id,
            "date_from": "2028-02-01",
            "date_to": "2028-02-29",
        },
    )
    assert response.status_code == 200, response.text
    assert (response.json()["status"], response.json()["value"]) == ("completed", 2900.0)


def test_turnover_with_no_employees_returns_insufficient_data(auth_client: TestClient, session: Session) -> None:
    enterprise_id = session.scalar(select(Enterprise.id).order_by(Enterprise.id).limit(1))
    response = auth_client.get(
        "/api/v1/metrics/turnover_rate",
        params={"enterprise_id": enterprise_id, "date_from": "2025-08-01", "date_to": "2025-08-31"},
    )
    assert response.status_code == 200, response.text
    assert (response.json()["status"], response.json()["value"]) == ("insufficient_data", None)
