from datetime import date
from decimal import Decimal

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.models import Base, Conversation, Department, Dismissal, EmploymentHistory, Enterprise, HRMetricPlan, Message


def test_migration_matches_models(session: Session) -> None:
    tables = set(inspect(session.connection()).get_table_names()) - {"alembic_version"}
    assert tables == set(Base.metadata.tables)
    assert compare_metadata(MigrationContext.configure(session.connection()), Base.metadata) == []


def test_plans_are_unique_for_enterprise_and_department(session: Session) -> None:
    plans = session.scalars(select(HRMetricPlan).order_by(HRMetricPlan.id)).all()
    assert {plan.department_id is None for plan in plans} == {True, False}
    for plan in plans:
        with pytest.raises(IntegrityError) as error, session.begin_nested():
            session.add(
                HRMetricPlan(
                    enterprise_id=plan.enterprise_id,
                    department_id=plan.department_id,
                    metric_code=plan.metric_code,
                    period=plan.period,
                    target_value=Decimal("1"),
                )
            )
            session.flush()
        assert error.value.orig.diag.constraint_name == "uq_metric_plan_scope"


def test_plan_cannot_use_another_enterprise_department(session: Session) -> None:
    north = session.scalars(select(Enterprise).where(Enterprise.name == "Север")).one()
    south = session.scalars(select(Enterprise).where(Enterprise.name == "Юг")).one()
    department = session.scalars(select(Department).where(Department.enterprise_id == south.id)).one()
    with pytest.raises(IntegrityError) as error, session.begin_nested():
        session.add(
            HRMetricPlan(
                enterprise_id=north.id,
                department_id=department.id,
                metric_code="headcount",
                period=date(2026, 9, 1),
                target_value=Decimal("2"),
            )
        )
        session.flush()
    assert error.value.orig.diag.constraint_name == "fk_metric_plan_department"


def test_dismissal_is_unique_for_employment(session: Session) -> None:
    dismissal = session.scalars(select(Dismissal)).one()
    with pytest.raises(IntegrityError) as error, session.begin_nested():
        session.add(
            Dismissal(
                employment_id=dismissal.employment_id, dismissal_date=dismissal.dismissal_date, reason="Повтор", voluntary=False
            )
        )
        session.flush()
    assert error.value.orig.diag.constraint_name == "dismissals_employment_id_key"


def test_invalid_employment_dates_are_rejected(session: Session) -> None:
    employment = session.scalars(select(EmploymentHistory).order_by(EmploymentHistory.id)).first()
    with pytest.raises(IntegrityError) as error, session.begin_nested():
        session.add(
            EmploymentHistory(
                employee_id=employment.employee_id,
                position_id=employment.position_id,
                employment_type="full_time",
                start_date=date(2026, 9, 2),
                end_date=date(2026, 9, 1),
            )
        )
        session.flush()
    assert error.value.orig.diag.constraint_name == "ck_employment_dates"


def test_message_analysis_json_round_trip(session: Session, legacy_conversation: Conversation) -> None:
    message = legacy_conversation.messages[-1]
    message_id = message.id
    plan = {"operation": "get_metric", "enterprise_ids": [1, 2], "period": {"month": 9, "year": 2026}}
    result = {"status": "completed", "rows": [{"turnover_percent": 33.3, "plan_percent": None}]}
    message.analysis_plan = plan
    message.result_data = result
    session.flush()
    session.expire_all()
    restored = session.get(Message, message_id)
    assert restored.analysis_plan == plan
    assert restored.result_data == result
    assert restored.created_at.tzinfo is not None
