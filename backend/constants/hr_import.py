from backend import models
from backend.constants.metrics import METRICS

TEMPLATE_FILENAME = "hr_data_template.xlsx"
TEMPLATE_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_UPLOAD_SIZE = 10 * 1024**2
MAX_UNPACKED_SIZE = 100 * 1024**2
MAX_SHEET_ROWS = 100_000
HEADERS = {
    "Оргструктура": ("Предприятие", "Отрасль", "Регион", "Подразделение", "Должность"),
    "Сотрудники": ("Код сотрудника", "Дата рождения", "Пол"),
    "Трудоустройство": (
        "Код сотрудника",
        "Номер договора",
        "Предприятие",
        "Подразделение",
        "Должность",
        "Дата начала работы",
        "Дата окончания работы",
        "Вид занятости",
        "Дата увольнения",
        "Причина увольнения",
        "Добровольное увольнение",
    ),
    "Оклады": (
        "Код сотрудника",
        "Номер договора",
        "Дата начала работы",
        "Дата начала действия оклада",
        "Дата окончания действия оклада",
        "Оклад, руб.",
    ),
    "Отсутствия": ("Код сотрудника", "Дата начала отсутствия", "Дата окончания отсутствия", "Вид отсутствия"),
    "Планы": ("Предприятие", "Подразделение", "Показатель плана", "Месяц плана", "Плановое значение"),
}
METRIC_CODES = {metric["name"]: metric["code"] for metric in METRICS}

HR_TABLES = (
    models.Enterprise.__table__,
    models.Department.__table__,
    models.Position.__table__,
    models.Employee.__table__,
    models.EmploymentHistory.__table__,
    models.Dismissal.__table__,
    models.SalaryHistory.__table__,
    models.Absence.__table__,
    models.HRMetricPlan.__table__,
)
