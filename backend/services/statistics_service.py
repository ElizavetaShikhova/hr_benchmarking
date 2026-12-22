from dataclasses import dataclass
from datetime import date
from functools import partial
from typing import Literal

from backend.constants.metrics import EMPLOYEE_DAY_FEATURES, METRICS_BY_CODE, MONTHS_PER_YEAR, STATISTIC_HANDLERS
from backend.repositories.hr_repository import HRRepository
from backend.services.analytics_service import calculate_metric

StatisticOperation = Literal["mean", "median", "min", "max", "sum", "count"]
StatisticSource = Literal["actual", "plan"]
type EnterpriseSelection = int | list[int] | Literal["all"]


@dataclass(frozen=True)
class StatisticsParameters:
    metric_code: str
    enterprise_ids: EnterpriseSelection
    date_from: date
    date_to: date
    source: StatisticSource = "actual"
    comparison: tuple[date, date] | None = None


@dataclass(frozen=True)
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
    value: float | None


def feature_unit(metric_code: str, source: StatisticSource) -> str | None:
    if source == "actual" and metric_code in EMPLOYEE_DAY_FEATURES:
        return EMPLOYEE_DAY_FEATURES[metric_code]
    metric = METRICS_BY_CODE.get(metric_code)
    return metric["unit"] if metric else None


def _select_enterprises(repository: HRRepository, selection: EnterpriseSelection) -> list[int] | None:
    if selection == "all":
        return repository.get_enterprise_ids(None)
    ids = [selection] if isinstance(selection, int) else sorted(set(selection))
    return ids if repository.get_enterprise_ids(ids) == ids else None


def calculate_statistics(
    operation: StatisticOperation, repository: HRRepository, parameters: StatisticsParameters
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
    if parameters.source == "plan":
        observation_unit = "enterprise_month"
        months = (end.year - start.year) * MONTHS_PER_YEAR + end.month - start.month + 1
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
        if item is not None and item.is_finite():
            values.append(item)

    sample_size = len(values)
    result = STATISTIC_HANDLERS[operation](values) if values or operation == "count" else None
    if operation == "count":
        unit = "наблюдений"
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
        value=float(result) if result is not None else None,
    )


calculate_mean = partial(calculate_statistics, "mean")
calculate_median = partial(calculate_statistics, "median")
calculate_min = partial(calculate_statistics, "min")
calculate_max = partial(calculate_statistics, "max")
calculate_sum = partial(calculate_statistics, "sum")
calculate_count = partial(calculate_statistics, "count")
