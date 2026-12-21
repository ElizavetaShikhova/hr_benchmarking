from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.database import SessionFactory
from backend.models import Base, Department, Employee, Enterprise
from backend.repositories.hr_repository import HRRepository
from backend.services.analytics_service import calculate_metric
from temporary_demo_data.expanded import load_expanded_demo
from temporary_demo_data.seed import load_demo


def row_counts(session: Session) -> dict[str, int]:
    return {table.name: session.scalar(select(func.count()).select_from(table)) for table in Base.metadata.sorted_tables}


@pytest.fixture
def session() -> Iterator[Session]:
    with SessionFactory() as session:
        yield session


def test_seed_populates_empty_database_and_is_repeatable(session: Session) -> None:
    assert load_demo(session), "Для проверки нужна пустая база с применёнными миграциями."
    session.flush()
    before = row_counts(session)
    assert before == {
        "enterprises": 2,
        "departments": 3,
        "positions": 3,
        "employees": 6,
        "employment_history": 7,
        "dismissals": 1,
        "salary_history": 8,
        "absences": 2,
        "hr_metric_plans": 3,
        "conversations": 0,
        "messages": 0,
        "users": 0,
        "auth_sessions": 0,
    }
    assert not load_demo(session)
    assert row_counts(session) == before


def test_expanded_dataset_preserves_the_control_data_and_covers_boundary_cases(session: Session) -> None:
    assert load_demo(session), "Для проверки нужна пустая база с применёнными миграциями."
    controls = set(session.execute(select(Enterprise.id, Enterprise.name)))
    assert load_expanded_demo(session) == 8
    after = row_counts(session)
    assert after["enterprises"] == 10
    assert after["employees"] == 875
    assert controls <= set(session.execute(select(Enterprise.id, Enterprise.name)))
    assert session.scalar(select(Employee.id).where(Employee.birth_date.is_(None)).limit(1)) is not None
    assert session.scalar(select(Employee.id).where(Employee.gender.is_(None)).limit(1)) is not None
    assert load_expanded_demo(session) == 0
    assert row_counts(session) == after

    enterprise = session.scalars(select(Enterprise).where(Enterprise.name == "Уральский модуль")).one()
    departments = {
        team.name: team.id for team in session.scalars(select(Department).where(Department.enterprise_id == enterprise.id))
    }
    repository = HRRepository(session)
    pilot_id = departments["Опытный участок"]
    start, end = date(2026, 9, 1), date(2026, 9, 30)
    gap, restored = date(2026, 9, 10), date(2026, 9, 16)
    for metric, date_from, date_to, expected in [
        ("hires", start, end, 2),
        ("dismissals", start, end, 1),
        ("headcount", end, end, 4),
        ("headcount", gap, gap, 1),
        ("absence_rate", start, end, Decimal("20")),
        ("average_salary", gap, gap, None),
        ("average_salary", restored, restored, Decimal("110000")),
    ]:
        assert calculate_metric(repository, metric, enterprise.id, pilot_id, date_from, date_to) == expected
    office_headcount = calculate_metric(repository, "headcount", enterprise.id, departments["Проектный офис"], start, end)
    assert office_headcount == 0
