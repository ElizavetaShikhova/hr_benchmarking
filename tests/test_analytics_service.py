import pytest

from backend.services.analytics_service import ArithmeticOperation, combine_metric_values


@pytest.mark.parametrize(
    ("operation", "left", "right", "expected"),
    [
        ("add", 0.1, 0.2, {"value": 0.3}),
        ("multiply", 0.0001, 0.0001, {"value": 1e-8}),
        ("divide", 0, 15, {"value": 0}),
        ("multiply", 1e308, 1e308, {"value": None, "reason": "numeric_overflow"}),
    ],
)
def test_arithmetic_precision_and_limits(operation: ArithmeticOperation, left: float, right: float, expected: dict) -> None:
    assert combine_metric_values(operation, left, right) == expected
