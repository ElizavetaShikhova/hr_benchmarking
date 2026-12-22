from collections.abc import Iterable, Iterator
from datetime import date
from decimal import Decimal
from itertools import groupby
from math import isfinite
from operator import itemgetter
from typing import Literal, NotRequired, TypedDict

from pydantic import BaseModel

from backend.constants.metrics import ARITHMETIC_OPERATORS, AVERAGE_DAYS_PER_YEAR, METRICS_BY_CODE, TURNOVER_METRIC_CODE
from backend.repositories.hr_repository import HRRepository

ArithmeticOperation = Literal["add", "subtract", "multiply", "divide"]
type TenurePeriod = tuple[int, date, date, bool | None]


class MetricValue(TypedDict):
    value: float | None
    reason: NotRequired[str]


class MetricResult(BaseModel):
    metric_code: str
    unit: str
    date_from: date
    date_to: date
    status: Literal["completed", "insufficient_data"]
    value: float | None


def combine_metric_values(operation: ArithmeticOperation, left: float | None, right: float | None) -> MetricValue:
    if operation == "divide" and right == 0:
        return {"value": None, "reason": "division_by_zero"}
    if left is None or right is None:
        return {"value": None}

    result = float(ARITHMETIC_OPERATORS[operation](Decimal(str(left)), Decimal(str(right))))
    if not isfinite(result):
        return {"value": None, "reason": "numeric_overflow"}
    return {"value": result}


def _continuous_start(periods: Iterator[TenurePeriod]) -> date:
    _, start, end, dismissed = next(periods)
    for _, next_start, next_end, next_dismissed in periods:
        gap = (next_start - end).days
        if gap > 1 or (gap == 1 and dismissed):
            start = next_start
        if next_end > end:
            end, dismissed = next_end, next_dismissed
        elif next_end == end:
            dismissed = dismissed and next_dismissed
    return start


def _average_tenure(periods: Iterable[TenurePeriod], as_of: date) -> Decimal | None:
    total_days = 0
    employee_count = 0
    for _, history in groupby(periods, key=itemgetter(0)):
        total_days += (as_of - _continuous_start(history)).days
        employee_count += 1
    if not employee_count:
        return None
    return Decimal(total_days) / (AVERAGE_DAYS_PER_YEAR * employee_count)


def _percentage(part: int, total: int) -> Decimal | None:
    return Decimal(part * 100) / total if total else None


def calculate_metric(
    repository: HRRepository,
    metric_code: str,
    enterprise_id: int,
    department_id: int | None,
    start: date,
    end: date,
    comparison: tuple[date, date] | None = None,
) -> Decimal | None:
    period_days = (end - start).days + 1

    if metric_code == "headcount":
        return Decimal(repository.count_employee_days(enterprise_id, department_id, end, end))
    if metric_code == "average_headcount":
        employee_days = repository.count_employee_days(enterprise_id, department_id, start, end)
        return Decimal(employee_days) / period_days
    if metric_code == "hires":
        return Decimal(repository.count_hires(enterprise_id, department_id, start, end))
    if metric_code in ("dismissals", "voluntary_dismissal_share"):
        total, voluntary = repository.count_dismissals(enterprise_id, department_id, start, end)
        return Decimal(total) if metric_code == "dismissals" else _percentage(voluntary, total)
    if metric_code == TURNOVER_METRIC_CODE:
        counts = repository.get_turnover_counts(enterprise_id, department_id, start, end)
        return _percentage(counts.dismissals * period_days, counts.employee_days)
    if metric_code == "average_salary":
        return repository.get_average_salary(enterprise_id, department_id, start, end)
    if metric_code == "salary_change":
        return repository.get_salary_change(enterprise_id, department_id, start, end, comparison) if comparison else None
    if metric_code == "absence_rate":
        absent, scheduled = repository.count_absence_days(enterprise_id, department_id, start, end)
        return _percentage(absent, scheduled)
    if metric_code == "average_tenure":
        periods = repository.get_tenure_periods(enterprise_id, department_id, end)
        return _average_tenure(periods, end)
    raise ValueError(f"Unsupported metric request: {metric_code}")


def calculate_metric_result(
    repository: HRRepository,
    metric_code: str,
    enterprise_id: int,
    start: date,
    end: date,
    department_id: int | None = None,
    comparison: tuple[date, date] | None = None,
) -> MetricResult:
    value = calculate_metric(repository, metric_code, enterprise_id, department_id, start, end, comparison)
    return MetricResult(
        metric_code=metric_code,
        unit=METRICS_BY_CODE[metric_code]["unit"],
        date_from=start,
        date_to=end,
        value=value,
        status="completed" if value is not None else "insufficient_data",
    )
