from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import partial
from statistics import mean, median
from typing import Literal

from pydantic.dataclasses import dataclass as validated_dataclass

from backend.config import METRICS_BY_CODE
from backend.repositories.hr_repository import HRRepository
from backend.services.analytics_service import calculate_metric

StatisticOperation = Literal["mean", "median", "min", "max", "sum", "count"]
StatisticSource = Literal["actual", "plan"]
type EnterpriseSelection = int | list[int] | Literal["all"]

EMPLOYEE_DAY_FEATURES = {"salary": "руб."}


def feature_unit(metric_code: str, source: StatisticSource) -> str | None:
    if source == "actual" and metric_code in EMPLOYEE_DAY_FEATURES:
        return EMPLOYEE_DAY_FEATURES[metric_code]
    metric = METRICS_BY_CODE.get(metric_code)
    return metric["unit"] if metric else None


@dataclass(frozen=True)
class StatisticsParameters:
    metric_code: str
    enterprise_ids: EnterpriseSelection
    date_from: date
    date_to: date
    source: StatisticSource = "actual"
    comparison: tuple[date, date] | None = None


@validated_dataclass(frozen=True)
class StatisticsResult:
    metric_code: str
    source: StatisticSource
    operation: StatisticOperation
    enterprise_ids: list[int]
    date_from: date
    date_to: date
    observation_unit: Literal["enterprise", "enterprise_month", "employee_day"]
    unit: str
    sample_size: int
    missing_count: int
    status: Literal["completed", "insufficient_data"]
    value: int | float | None


def _select_enterprises(repository: HRRepository, selection: EnterpriseSelection) -> list[int] | None:
    if selection == "all":
        return repository.get_enterprise_ids(None)
    ids = [selection] if isinstance(selection, int) else sorted(set(selection))
    return ids if repository.get_enterprise_ids(ids) == ids else None


def _summarize(
    operation: StatisticOperation,
    statistic: Callable[[list[Decimal]], int | Decimal],
    repository: HRRepository,
    parameters: StatisticsParameters,
) -> StatisticsResult | None:
    metric_code = parameters.metric_code
    start, end = parameters.date_from, parameters.date_to
    unit = feature_unit(metric_code, parameters.source)
    if unit is None:
        raise ValueError(f"Unknown feature: {metric_code}")

    ids = _select_enterprises(repository, parameters.enterprise_ids)
    if ids is None:
        return None

    expected = None
    observations: Iterable[int | Decimal | None]
    if parameters.source == "plan":
        observation_unit = "enterprise_month"
        months = (end.year - start.year) * 12 + end.month - start.month + 1
        expected = len(ids) * months
        observations = repository.get_plan_observations(metric_code, ids, start, end)
    elif metric_code == "salary":
        observation_unit = "employee_day"
        observations = repository.get_salary_observations(ids, start, end)
    else:
        observation_unit = "enterprise"
        observations = (
            calculate_metric(repository, metric_code, enterprise_id, None, start, end, parameters.comparison)
            for enterprise_id in ids
        )

    values = []
    observed = 0
    for item in observations:
        observed += 1
        if item is not None and (value := Decimal(item)).is_finite():
            values.append(value)

    sample_size = len(values)
    result = statistic(values) if values or operation == "count" else None
    if operation == "count":
        unit = "набл."
    return StatisticsResult(
        metric_code=metric_code,
        source=parameters.source,
        operation=operation,
        enterprise_ids=ids,
        date_from=start,
        date_to=end,
        observation_unit=observation_unit,
        unit=unit,
        sample_size=sample_size,
        missing_count=(observed if expected is None else expected) - sample_size,
        status="completed" if result is not None else "insufficient_data",
        value=result,
    )


calculate_mean = partial(_summarize, "mean", mean)
calculate_median = partial(_summarize, "median", median)
calculate_min = partial(_summarize, "min", min)
calculate_max = partial(_summarize, "max", max)
calculate_sum = partial(_summarize, "sum", sum)
calculate_count = partial(_summarize, "count", len)

STATISTIC_HANDLERS = {
    "mean": calculate_mean,
    "median": calculate_median,
    "min": calculate_min,
    "max": calculate_max,
    "sum": calculate_sum,
    "count": calculate_count,
}
