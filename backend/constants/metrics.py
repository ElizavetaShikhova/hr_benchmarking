from decimal import Decimal
from operator import add, mul, sub, truediv
from statistics import mean, median

MONTHS_PER_YEAR = 12
AVERAGE_DAYS_PER_YEAR = Decimal("365.25")
ARITHMETIC_OPERATORS = {"add": add, "subtract": sub, "multiply": mul, "divide": truediv}
ARITHMETIC_FIELDS = {"add": "sum", "subtract": "difference", "multiply": "product", "divide": "ratio"}
STATISTIC_HANDLERS = {"mean": mean, "median": median, "min": min, "max": max, "sum": sum, "count": len}
EMPLOYEE_DAY_FEATURES = {"salary": "руб."}
TURNOVER_METRIC_CODE = "turnover_rate"
METRICS = (
    {"code": "headcount", "name": "Численность на дату", "unit": "чел."},
    {"code": "average_headcount", "name": "Средняя численность за период", "unit": "чел."},
    {"code": "hires", "name": "Принято сотрудников", "unit": "чел."},
    {"code": "dismissals", "name": "Уволено сотрудников", "unit": "чел."},
    {"code": TURNOVER_METRIC_CODE, "name": "Текучесть кадров", "unit": "%"},
    {"code": "voluntary_dismissal_share", "name": "Доля добровольных увольнений", "unit": "%"},
    {"code": "average_salary", "name": "Средняя зарплата", "unit": "руб."},
    {"code": "salary_change", "name": "Изменение средней зарплаты", "unit": "руб."},
    {"code": "absence_rate", "name": "Уровень отсутствий", "unit": "%"},
    {"code": "average_tenure", "name": "Средний стаж", "unit": "лет"},
)
METRICS_BY_CODE = {metric["code"]: metric for metric in METRICS}
