from collections.abc import Iterable, Sequence
from datetime import date
from decimal import Decimal
from typing import NamedTuple

from sqlalchemy import Date, and_, case, distinct, func, literal, select, true, tuple_
from sqlalchemy.orm import Session
from sqlalchemy.sql import FromClause, Select

from backend.models import Absence, Department, Dismissal, EmploymentHistory, Enterprise, HRMetricPlan, Position, SalaryHistory


class TurnoverCounts(NamedTuple):
    employee_days: int
    dismissals: int


class HRRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_enterprises(self) -> Sequence[Enterprise]:
        return self.session.scalars(select(Enterprise).order_by(Enterprise.name, Enterprise.id)).all()

    def get_enterprise_ids(self, enterprise_ids: Sequence[int] | None) -> list[int]:
        query = select(Enterprise.id).order_by(Enterprise.id)
        if enterprise_ids is not None:
            query = query.where(Enterprise.id.in_(enterprise_ids))
        return list(self.session.scalars(query))

    def enterprise_exists(self, enterprise_id: int) -> bool:
        return self.session.scalar(select(Enterprise.id).where(Enterprise.id == enterprise_id)) is not None

    def get_departments(self, enterprise_id: int) -> Sequence[Department]:
        query = select(Department).where(Department.enterprise_id == enterprise_id)
        return self.session.scalars(query.order_by(Department.name, Department.id)).all()

    def department_exists(self, enterprise_id: int, department_id: int) -> bool:
        query = select(Department.id).where(Department.enterprise_id == enterprise_id, Department.id == department_id)
        return self.session.scalar(query) is not None

    def _employments(self, enterprise: int | Sequence[int], department_id: int | None = None) -> Select:
        enterprise_ids = [enterprise] if isinstance(enterprise, int) else enterprise
        query = (
            select(
                EmploymentHistory.id,
                EmploymentHistory.employee_id,
                EmploymentHistory.start_date,
                EmploymentHistory.end_date,
                Department.enterprise_id,
            )
            .join(Position, EmploymentHistory.position_id == Position.id)
            .join(Department, Position.department_id == Department.id)
            .where(Department.enterprise_id.in_(enterprise_ids))
        )
        if department_id is not None:
            query = query.where(Department.id == department_id)
        return query

    def _daily_employments(self, employments: FromClause, period_start: date, period_end: date) -> Select:
        offsets = func.generate_series(0, (period_end - period_start).days).table_valued("offset_days").render_derived()
        day = literal(period_start, Date) + offsets.c.offset_days
        active = and_(employments.c.start_date <= day, (employments.c.end_date >= day) | employments.c.end_date.is_(None))
        return select(day.label("day"), employments.c.employee_id, employments.c.id, employments.c.enterprise_id).select_from(
            offsets.join(employments, active)
        )

    def _employee_days(self, employments: FromClause, period_start: date, period_end: date) -> Select:
        days = self._daily_employments(employments, period_start, period_end).subquery()
        return select(func.count(distinct(tuple_(days.c.day, days.c.employee_id))))

    def _dismissals(self, employments: FromClause, period_start: date, period_end: date) -> Select:
        total = func.count(Dismissal.id)
        return (
            select(total, total.filter(Dismissal.voluntary))
            .select_from(Dismissal)
            .join(employments, Dismissal.employment_id == employments.c.id)
            .where(Dismissal.dismissal_date.between(period_start, period_end))
        )

    def count_employee_days(self, enterprise_id: int, department_id: int | None, start: date, end: date) -> int:
        employments = self._employments(enterprise_id, department_id).subquery()
        return self.session.execute(self._employee_days(employments, start, end)).scalar_one()

    def count_dismissals(self, enterprise_id: int, department_id: int | None, start: date, end: date) -> tuple[int, int]:
        employments = self._employments(enterprise_id, department_id).subquery()
        total, voluntary = self.session.execute(self._dismissals(employments, start, end)).one()
        return total, voluntary

    def count_hires(self, enterprise_id: int, department_id: int | None, start: date, end: date) -> int:
        candidate = self._employments(enterprise_id, department_id).subquery()
        previous = self._employments(enterprise_id).subquery()
        continuous = (
            select(previous.c.id)
            .select_from(previous)
            .outerjoin(Dismissal, Dismissal.employment_id == previous.c.id)
            .where(
                previous.c.employee_id == candidate.c.employee_id,
                previous.c.start_date < candidate.c.start_date,
                (previous.c.end_date >= candidate.c.start_date - 1) | previous.c.end_date.is_(None),
                Dismissal.dismissal_date.is_(None) | (Dismissal.dismissal_date >= candidate.c.start_date),
            )
            .exists()
        )
        query = select(func.count(distinct(tuple_(candidate.c.employee_id, candidate.c.start_date)))).where(
            candidate.c.start_date.between(start, end), ~continuous
        )
        return self.session.execute(query).scalar_one()

    def _daily_salary(self, employments: Select, start: date, end: date) -> Select:
        days = self._daily_employments(employments.subquery(), start, end).subquery()
        rate = (
            select(func.nullif(SalaryHistory.salary, Decimal("NaN")).label("salary"))
            .where(
                SalaryHistory.employment_id == days.c.id,
                SalaryHistory.effective_from <= days.c.day,
                (SalaryHistory.effective_to >= days.c.day) | SalaryHistory.effective_to.is_(None),
            )
            .order_by(SalaryHistory.effective_from.desc(), SalaryHistory.id.desc())
            .limit(1)
            .lateral()
        )
        return (
            select(func.sum(rate.c.salary).label("total"), (func.count(rate.c.salary) == func.count()).label("complete"))
            .select_from(days.outerjoin(rate, true()))
            .group_by(days.c.enterprise_id, days.c.day, days.c.employee_id)
        )

    def _average_salary(self, enterprise_id: int, department_id: int | None, start: date, end: date) -> Select:
        pay = self._daily_salary(self._employments(enterprise_id, department_id), start, end).subquery()
        return select(case((func.bool_and(pay.c.complete), func.avg(pay.c.total))))

    def get_salary_observations(self, enterprise_ids: Sequence[int], start: date, end: date) -> Iterable[Decimal | None]:
        pay = self._daily_salary(self._employments(enterprise_ids), start, end).subquery()
        return self.session.scalars(select(case((pay.c.complete, pay.c.total))))

    def get_plan_observations(
        self, metric_code: str, enterprise_ids: Sequence[int], start: date, end: date
    ) -> Iterable[Decimal]:
        query = select(HRMetricPlan.target_value).where(
            HRMetricPlan.metric_code == metric_code,
            HRMetricPlan.enterprise_id.in_(enterprise_ids),
            HRMetricPlan.department_id.is_(None),
            HRMetricPlan.period.between(start.replace(day=1), end.replace(day=1)),
            func.extract("day", HRMetricPlan.period) == 1,
        )
        return self.session.scalars(query)

    def get_average_salary(self, enterprise_id: int, department_id: int | None, start: date, end: date) -> Decimal | None:
        return self.session.scalar(self._average_salary(enterprise_id, department_id, start, end))

    def get_salary_change(
        self, enterprise_id: int, department_id: int | None, start: date, end: date, comparison: tuple[date, date]
    ) -> Decimal | None:
        current = self._average_salary(enterprise_id, department_id, start, end).scalar_subquery()
        comparison_start, comparison_end = comparison
        previous = self._average_salary(enterprise_id, department_id, comparison_start, comparison_end).scalar_subquery()
        return self.session.scalar(select(current - previous))

    def count_absence_days(self, enterprise_id: int, department_id: int | None, start: date, end: date) -> tuple[int, int]:
        employments = self._employments(enterprise_id, department_id).subquery()
        days = self._daily_employments(employments, start, end).subquery()
        workdays = select(days.c.day, days.c.employee_id).where(func.extract("isodow", days.c.day) <= 5).distinct().subquery()
        absence = (
            select(Absence.id)
            .where(Absence.employee_id == workdays.c.employee_id, workdays.c.day.between(Absence.start_date, Absence.end_date))
            .exists()
        )
        absent, scheduled = self.session.execute(select(func.count().filter(absence), func.count()).select_from(workdays)).one()
        return absent, scheduled

    def get_tenure_periods(
        self, enterprise_id: int, department_id: int | None, as_of: date
    ) -> Iterable[tuple[int, date, date, bool | None]]:
        scope = self._employments(enterprise_id, department_id).subquery()
        not_ended = (scope.c.end_date >= as_of) | scope.c.end_date.is_(None)
        active = select(scope.c.employee_id).where(scope.c.start_date <= as_of, not_ended)
        history = self._employments(enterprise_id).subquery()
        end_date = func.least(func.coalesce(history.c.end_date, as_of), as_of)
        query = (
            select(history.c.employee_id, history.c.start_date, end_date, Dismissal.dismissal_date == end_date)
            .select_from(history)
            .outerjoin(Dismissal, Dismissal.employment_id == history.c.id)
            .where(history.c.employee_id.in_(active), history.c.start_date <= as_of)
            .order_by(history.c.employee_id, history.c.start_date, history.c.id)
        )
        return map(tuple, self.session.execute(query))

    def get_turnover_counts(
        self, enterprise_id: int, department_id: int | None, period_start: date, period_end: date
    ) -> TurnoverCounts:
        employments = self._employments(enterprise_id, department_id).cte("scoped_employments")
        employee_days = self._employee_days(employments, period_start, period_end).scalar_subquery()
        dismissals = (
            self._dismissals(employments, period_start, period_end)
            .with_only_columns(func.count(Dismissal.id))
            .scalar_subquery()
        )
        employee_day_count, dismissal_count = self.session.execute(select(employee_days, dismissals)).one()
        return TurnoverCounts(employee_day_count, dismissal_count)
