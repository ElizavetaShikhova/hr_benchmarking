import pytest

from backend.services.analytics_service import ArithmeticOperation, combine_metric_values


@pytest.mark.parametrize(
    ("operation", "left", "right", "expected"),
    [
        ("add", 0.1, 0.2, {"value": 0.3}),
        ("subtract", 12, 15, {"value": -3}),
        ("multiply", 12, 15, {"value": 180}),
        ("multiply", 0.0001, 0.0001, {"value": 1e-8}),
        ("divide", 12, 15, {"value": 0.8}),
        ("divide", 0, 15, {"value": 0}),
        ("divide", 12, 0, {"value": None, "reason": "division_by_zero"}),
        ("multiply", 1e308, 1e308, {"value": None, "reason": "numeric_overflow"}),
    ],
)
def test_arithmetic_operations(operation: ArithmeticOperation, left: float, right: float, expected: dict) -> None:
    assert combine_metric_values(operation, left, right) == expected
