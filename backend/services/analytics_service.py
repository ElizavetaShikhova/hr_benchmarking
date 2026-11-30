from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from itertools import groupby
from operator import itemgetter
from typing import Optional, Union

from backend.config import METRIC_DECIMAL_PLACES, TURNOVER_METRIC_CODE
from backend.repositories.hr_repository import HRRepository


def format_metric_value(value: Optional[Union[int, Decimal]], unit: str) -> Optional[Union[int, float]]:
    if isinstance(value, Decimal):
        precision = 2 if unit == "руб." else METRIC_DECIMAL_PLACES
        return float(round(value, precision))
    return value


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
    if metric_code == "salary_change" and comparison is not None:
        return repository.get_salary_change(*period, comparison)
    if metric_code == "absence_rate":
        absent, scheduled = repository.count_absence_days(*period)
        return Decimal(absent * 100) / scheduled if scheduled else None
    if metric_code == "average_tenure":
        return _average_tenure(repository.get_tenure_periods(*scope, end), end)
    raise ValueError(f"Unsupported metric request: {metric_code}")
