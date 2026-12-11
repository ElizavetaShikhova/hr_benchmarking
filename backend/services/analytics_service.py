from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from itertools import groupby
from math import isfinite
from operator import add, itemgetter, mul, sub, truediv
from typing import Literal, NotRequired, Optional, TypedDict, Union

from pydantic import BaseModel

from backend.config import METRICS_BY_CODE, TURNOVER_METRIC_CODE
from backend.repositories.hr_repository import HRRepository


ArithmeticOperation = Literal["add", "subtract", "multiply", "divide"]
_OPERATORS = {"add": add, "subtract": sub, "multiply": mul, "divide": truediv}


class MetricValue(TypedDict):
    value: int | float | None
    reason: NotRequired[str]


def combine_metric_values(operation: ArithmeticOperation, left: int | float | None, right: int | float | None) -> MetricValue:
    if operation == "divide" and right == 0:
        return {"value": None, "reason": "division_by_zero"}
    if left is None or right is None:
        return {"value": None}

    result = float(_OPERATORS[operation](Decimal(str(left)), Decimal(str(right))))
    if not isfinite(result):
        return {"value": None, "reason": "numeric_overflow"}
    return {"value": result}


def _average_tenure(periods: Iterable[tuple[int, date, date, Optional[bool]]], as_of: date) -> Optional[Decimal]:
    days = []
    for _, employee_periods in groupby(periods, key=itemgetter(0)):
        _, start, end, dismissed = next(employee_periods)
        for _, next_start, next_end, next_dismissed in employee_periods:
            gap = (next_start - end).days
            if gap > 1 or (gap == 1 and dismissed):
                start, end, dismissed = next_start, next_end, next_dismissed
            elif next_end > end:
                end, dismissed = next_end, next_dismissed
            elif next_end == end:
                dismissed = dismissed and next_dismissed
        days.append((as_of - start).days)
    return Decimal(sum(days)) / (Decimal("365.25") * len(days)) if days else None


def calculate_metric(
    repository: HRRepository, metric_code: str, enterprise_id: int, department_id: Optional[int],
    start: date, end: date, comparison: Optional[tuple[date, date]] = None,
) -> Optional[Union[int, Decimal]]:
    scope = (enterprise_id, department_id)
    period = (*scope, start, end)
    period_days = (end - start).days + 1

    if metric_code == "headcount":
        return repository.count_employee_days(*scope, end, end)
    if metric_code == "average_headcount":
        return Decimal(repository.count_employee_days(*period)) / period_days
    if metric_code == "hires":
        return repository.count_hires(*period)
    if metric_code in ("dismissals", "voluntary_dismissal_share"):
        total, voluntary = repository.count_dismissals(*period)
        return total if metric_code == "dismissals" else (Decimal(voluntary * 100) / total if total else None)
    if metric_code == TURNOVER_METRIC_CODE:
        counts = repository.get_turnover_counts(*period)
        return Decimal(counts.dismissals * period_days * 100) / counts.employee_days if counts.employee_days else None
    if metric_code == "average_salary":
        return repository.get_average_salary(*period)
    if metric_code == "salary_change":
        return repository.get_salary_change(*period, comparison) if comparison is not None else None
    if metric_code == "absence_rate":
        absent, scheduled = repository.count_absence_days(*period)
        return Decimal(absent * 100) / scheduled if scheduled else None
    if metric_code == "average_tenure":
        return _average_tenure(repository.get_tenure_periods(*scope, end), end)
    raise ValueError(f"Unsupported metric request: {metric_code}")


class MetricResult(BaseModel):
    metric_code: str
    unit: str
    date_from: date
    date_to: date
    status: Literal["completed", "insufficient_data"]
    value: Optional[Union[int, float]]


def calculate_metric_result(
    repository: HRRepository, metric_code: str, enterprise_id: int, start: date, end: date, *,
    department_id: Optional[int] = None, comparison: Optional[tuple[date, date]] = None,
) -> MetricResult:
    value = calculate_metric(repository, metric_code, enterprise_id, department_id, start, end, comparison)
    return MetricResult(metric_code=metric_code, unit=METRICS_BY_CODE[metric_code]["unit"], date_from=start, date_to=end,
                        value=value, status="completed" if value is not None else "insufficient_data")
