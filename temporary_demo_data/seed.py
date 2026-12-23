from datetime import date
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.constants.metrics import TURNOVER_METRIC_CODE
from backend.database import SessionFactory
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


def employment(
    employee: Employee, position: Position, start: date, end: date | None = None, employment_type: str = "full_time"
) -> EmploymentHistory:
    return EmploymentHistory(
        employee_id=employee.id, position_id=position.id, start_date=start, end_date=end, employment_type=employment_type
    )


def salary(job: EmploymentHistory, amount: int, start: date | None = None, end: date | None = None) -> SalaryHistory:
    return SalaryHistory(
        employment_id=job.id,
        salary=Decimal(amount),
        effective_from=start or job.start_date,
        effective_to=end if end is not None else job.end_date,
    )


def load_demo(session: Session) -> bool:
    session.execute(text("LOCK TABLE enterprises, employees IN SHARE ROW EXCLUSIVE MODE"))
    if any(session.scalar(select(model.id).limit(1)) is not None for model in (Enterprise, Employee)):
        return False

    north = Enterprise(name="Север", industry="Промышленность", region="Северный")
    south = Enterprise(name="Юг", industry="Промышленность", region="Южный")
    session.add_all([north, south])
    session.flush()

    north_production = Department(enterprise_id=north.id, name="Производство")
    north_admin = Department(enterprise_id=north.id, name="Администрация")
    south_production = Department(enterprise_id=south.id, name="Производство")
    session.add_all([north_production, north_admin, south_production])
    session.flush()

    north_worker_role = Position(department_id=north_production.id, title="Инженер")
    north_admin_role = Position(department_id=north_admin.id, title="Менеджер")
    south_worker_role = Position(department_id=south_production.id, title="Инженер")
    employees = [
        Employee(birth_date=date(1990 + index, 1, 1), gender=gender)
        for index, gender in enumerate(["female", "male", "female", "male", "female", "male"])
    ]
    session.add_all([north_worker_role, north_admin_role, south_worker_role] + employees)
    session.flush()

    start = date(2025, 9, 1)
    first_half_end = date(2026, 9, 15)
    second_half_start = date(2026, 9, 16)
    north_worker = employment(employees[0], north_worker_role, start)
    north_leaver = employment(employees[1], north_worker_role, start, first_half_end)
    north_hire = employment(employees[2], north_worker_role, second_half_start)
    transfer_from = employment(employees[3], north_worker_role, start, first_half_end)
    transfer_to = employment(employees[3], north_admin_role, second_half_start)
    south_workers = [employment(employee, south_worker_role, start) for employee in employees[4:]]
    session.add_all([north_worker, north_leaver, north_hire, transfer_from, transfer_to] + south_workers)
    session.flush()

    session.add(
        Dismissal(
            employment_id=north_leaver.id, dismissal_date=first_half_end, reason="По собственному желанию", voluntary=True
        )
    )

    session.add_all(
        [
            salary(north_worker, 80000, end=date(2026, 8, 31)),
            salary(north_worker, 90000, start=date(2026, 9, 1)),
            salary(north_leaver, 60000),
            salary(north_hire, 60000),
            salary(transfer_from, 30000),
            salary(transfer_to, 30000),
            Absence(
                employee_id=employees[0].id, start_date=date(2026, 9, 7), end_date=date(2026, 9, 11), absence_type="vacation"
            ),
            Absence(
                employee_id=employees[4].id, start_date=date(2026, 9, 14), end_date=date(2026, 9, 15), absence_type="sick_leave"
            ),
        ]
    )
    session.add_all(salary(worker, 60000) for worker in south_workers)
    for enterprise, department_id, target in [(north, None, 20), (south, None, 5), (north, north_production.id, 25)]:
        session.add(
            HRMetricPlan(
                enterprise_id=enterprise.id,
                department_id=department_id,
                metric_code=TURNOVER_METRIC_CODE,
                period=date(2026, 9, 1),
                target_value=Decimal(target),
            )
        )

    return True


def main() -> None:
    with SessionFactory.begin() as session:
        loaded = load_demo(session)
    print("Демонстрационные данные загружены." if loaded else "В базе уже есть HR-данные, загрузка пропущена.")


if __name__ == "__main__":
    main()
