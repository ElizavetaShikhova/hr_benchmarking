from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from statistics import mean, median
from typing import Literal, Optional, Union

from pydantic.dataclasses import dataclass as validated_dataclass

from backend.config import METRICS_BY_CODE
from backend.repositories.hr_repository import HRRepository
from backend.services.analytics_service import calculate_metric

StatisticOperation = Literal["mean", "median", "min", "max", "sum", "count"]
StatisticSource = Literal["actual", "plan"]
EnterpriseSelection = Union[int, list[int], Literal["all"]]

EMPLOYEE_DAY_FEATURES = {"salary": ("руб.", HRRepository.get_salary_observations)}


def feature_unit(metric_code: str, source: StatisticSource) -> Optional[str]:
    if source == "actual" and metric_code in EMPLOYEE_DAY_FEATURES:
        return EMPLOYEE_DAY_FEATURES[metric_code][0]
    metric = METRICS_BY_CODE.get(metric_code)
    return metric["unit"] if metric else None


@dataclass(frozen=True)
class StatisticsParameters:
    metric_code: str
    enterprise_ids: EnterpriseSelection
    date_from: date
    date_to: date
    source: StatisticSource = "actual"
    comparison: Optional[tuple[date, date]] = None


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
    value: Optional[Union[int, float]]


def _summarize(
    repository: HRRepository, parameters: StatisticsParameters, operation: StatisticOperation,
    statistic: Callable[[list[Decimal]], Union[int, Decimal]],
) -> Optional[StatisticsResult]:
    metric_code = parameters.metric_code
    start, end = parameters.date_from, parameters.date_to
    unit = feature_unit(metric_code, parameters.source)
    if unit is None:
        raise ValueError(f"Unknown feature: {metric_code}")

    enterprise_ids = parameters.enterprise_ids
    if enterprise_ids == "all":
        selection = None
    else:
        selection = [enterprise_ids] if isinstance(enterprise_ids, int) else sorted(set(enterprise_ids))
    ids = repository.get_enterprise_ids(selection)
    if selection is not None and ids != selection:
        return None

    expected = None
    observations: Iterable[Optional[Union[int, Decimal]]]
    if parameters.source == "plan":
        observation_unit = "enterprise_month"
        months = (end.year - start.year) * 12 + end.month - start.month + 1
        expected = len(ids) * months
        observations = repository.get_plan_observations(metric_code, ids, start, end)
    elif metric_code in EMPLOYEE_DAY_FEATURES:
        observation_unit = "employee_day"
        _, provider = EMPLOYEE_DAY_FEATURES[metric_code]
        observations = provider(repository, ids, start, end)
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
        metric_code=metric_code, source=parameters.source, operation=operation, enterprise_ids=ids,
        date_from=start, date_to=end,
        observation_unit=observation_unit, unit=unit, sample_size=sample_size,
        missing_count=(observed if expected is None else expected) - sample_size,
        status="completed" if result is not None else "insufficient_data", value=result,
    )


def calculate_mean(repository: HRRepository, parameters: StatisticsParameters) -> Optional[StatisticsResult]:
    return _summarize(repository, parameters, "mean", mean)


def calculate_median(repository: HRRepository, parameters: StatisticsParameters) -> Optional[StatisticsResult]:
    return _summarize(repository, parameters, "median", median)


def calculate_min(repository: HRRepository, parameters: StatisticsParameters) -> Optional[StatisticsResult]:
    return _summarize(repository, parameters, "min", min)


def calculate_max(repository: HRRepository, parameters: StatisticsParameters) -> Optional[StatisticsResult]:
    return _summarize(repository, parameters, "max", max)


def calculate_sum(repository: HRRepository, parameters: StatisticsParameters) -> Optional[StatisticsResult]:
    return _summarize(repository, parameters, "sum", sum)


def calculate_count(repository: HRRepository, parameters: StatisticsParameters) -> Optional[StatisticsResult]:
    return _summarize(repository, parameters, "count", len)


STATISTIC_HANDLERS = {
    "mean": calculate_mean,
    "median": calculate_median,
    "min": calculate_min,
    "max": calculate_max,
    "sum": calculate_sum,
    "count": calculate_count,
}
