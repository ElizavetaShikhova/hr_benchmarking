from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.database import SessionFactory
from backend.models import Base
from temporary_demo_data.seed import load_demo


def row_counts(session: Session) -> dict[str, int]:
    return {
        table.name: session.scalar(select(func.count()).select_from(table)) for table in Base.metadata.sorted_tables
    }


def test_seed_populates_empty_database_and_is_repeatable() -> None:
    with SessionFactory() as session:
        assert load_demo(session), "Для проверки нужна пустая база с применёнными миграциями."
        session.flush()
        before = row_counts(session)
        assert before == {
            "enterprises": 2, "departments": 3, "positions": 3, "employees": 6, "employment_history": 7,
            "dismissals": 1, "salary_history": 0, "absences": 0, "hr_metric_plans": 3,
            "conversations": 0, "messages": 0, "users": 0, "auth_sessions": 0,
        }
        assert not load_demo(session)
        assert row_counts(session) == before
