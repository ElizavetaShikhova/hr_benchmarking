from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import BinaryIO, TypeVar
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from defusedxml.common import DefusedXmlException
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import Table, delete, insert, text
from sqlalchemy.orm import Session

from backend.config import METRICS
from backend.models import (
    Absence, Department, Dismissal, Employee, EmploymentHistory, Enterprise, HRMetricPlan, Position, SalaryHistory,
)

MAX_UPLOAD_SIZE = 10 * 1024**2
MAX_UNPACKED_SIZE = 100 * 1024**2
MAX_SHEET_ROWS = 100_000
HEADERS = {
    "Оргструктура": ("Предприятие", "Отрасль", "Регион", "Подразделение", "Должность"),
    "Сотрудники": ("Код сотрудника", "Дата рождения", "Пол"),
    "Трудоустройство": (
        "Код сотрудника", "Номер договора", "Предприятие", "Подразделение", "Должность",
        "Дата начала работы", "Дата окончания работы", "Вид занятости", "Дата увольнения",
        "Причина увольнения", "Добровольное увольнение",
    ),
    "Оклады": (
        "Код сотрудника", "Номер договора", "Дата начала работы", "Дата начала действия оклада",
        "Дата окончания действия оклада", "Оклад, руб.",
    ),
    "Отсутствия": ("Код сотрудника", "Дата начала отсутствия", "Дата окончания отсутствия", "Вид отсутствия"),
    "Планы": ("Предприятие", "Подразделение", "Показатель плана", "Месяц плана", "Плановое значение"),
}
METRIC_CODES = {metric["name"]: metric["code"] for metric in METRICS}
HR_TABLES = tuple(model.__table__ for model in (
    Enterprise, Department, Position, Employee, EmploymentHistory, Dismissal, SalaryHistory, Absence, HRMetricPlan,
))
RecordValue = TypeVar("RecordValue")


class HRImportError(ValueError):
    pass


class HRImportTooLarge(HRImportError):
    pass


class Row:
    def __init__(self, sheet: str, number: int, values: tuple):
        self.sheet = sheet
        self.number = number
        self.values = values

    def error(self, message: str) -> HRImportError:
        return HRImportError(f"Лист «{self.sheet}», строка {self.number}: {message}")

    def string(self, column: int, *, optional: bool = False, identifier: bool = False) -> str | None:
        value = self.values[column]
        if identifier and type(value) is int:
            value = str(value)
        if isinstance(value, str):
            value = value.strip() or None
        if value is None and optional:
            return None
        if not isinstance(value, str) or "\x00" in value:
            raise self.error(f"Укажите текст в столбце «{HEADERS[self.sheet][column]}».")
        return value

    def date(self, column: int, *, optional: bool = False) -> date | None:
        value = self.values[column]
        if value is None and optional:
            return None
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            try:
                return date.fromisoformat(value.strip())
            except ValueError:
                pass
        raise self.error(f"Укажите дату в столбце «{HEADERS[self.sheet][column]}».")

    def period(self, start_column: int, end_column: int, *, open_ended: bool = True) -> tuple[date, date | None]:
        start = self.date(start_column)
        end = self.date(end_column, optional=open_ended)
        if end is not None and end < start:
            raise self.error("Дата окончания раньше даты начала.")
        return start, end

    def decimal(self, column: int, places: int) -> Decimal:
        value = self.values[column]
        try:
            number = Decimal(str(value).strip().replace(",", "."))
            if (
                number.is_finite()
                and abs(number) < 10 ** (14 - places)
                and number == number.quantize(Decimal(1).scaleb(-places))
            ):
                return number
        except InvalidOperation:
            pass
        raise self.error(f"Укажите число с точностью до {places} знаков в столбце «{HEADERS[self.sheet][column]}».")

    def find(self, records: dict[object, RecordValue], key: object, description: str) -> RecordValue:
        try:
            return records[key]
        except KeyError:
            raise self.error(f"В файле не найдена связанная запись: {description}.") from None


def sheet_rows(book, sheet: str) -> Iterator[Row]:
    headers = HEADERS[sheet]
    if not any(worksheet.title == sheet for worksheet in book.worksheets):
        raise HRImportError(f"Отсутствует лист «{sheet}».")
    worksheet = book[sheet]
    worksheet.reset_dimensions()
    rows = worksheet.iter_rows()
    header = tuple(cell.value for cell in next(rows, ()))
    if header[:len(headers)] != headers or any(value is not None for value in header[len(headers):]):
        raise HRImportError(f"Лист «{sheet}»: заголовки столбцов должны совпадать с шаблоном.")

    for number, cells in enumerate(rows, start=2):
        if number > MAX_SHEET_ROWS + 1:
            raise HRImportTooLarge(f"Лист «{sheet}» превышает лимит в {MAX_SHEET_ROWS} строк данных.")
        values = tuple(cell.value for cell in cells)
        if all(value is None or isinstance(value, str) and not value.strip() for value in values):
            continue
        row = Row(sheet, number, values[:len(headers)] + (None,) * max(0, len(headers) - len(values)))
        if any(value is not None for value in values[len(headers):]):
            raise row.error("Лишние столбцы за пределами шаблона.")
        if any(cell.data_type in {"f", "e"} for cell in cells):
            raise row.error("Используйте значения без формул и ошибок Excel.")
        yield row


def parse_workbook(file: BinaryIO) -> dict[Table, list[dict]]:
    file.seek(0, 2)
    if file.tell() > MAX_UPLOAD_SIZE:
        raise HRImportTooLarge("Размер XLSX превышает 10 МБ.")
    file.seek(0)
    try:
        with ZipFile(file) as archive:
            if sum(part.file_size for part in archive.infolist()) > MAX_UNPACKED_SIZE:
                raise HRImportTooLarge("Распакованный XLSX превышает 100 МБ.")
        file.seek(0)
        book = load_workbook(file, read_only=True, keep_links=False)
        try:
            return collect_data(book)
        finally:
            book.close()
    except HRImportError:
        raise
    except (BadZipFile, InvalidFileException, ParseError, DefusedXmlException, ValueError, KeyError,
            IndexError, TypeError, OSError, RuntimeError, OverflowError, ZlibError) as exc:
        raise HRImportError("Не удалось прочитать XLSX. Загрузите заполненный шаблон.") from exc


def collect_data(book) -> dict[Table, list[dict]]:
    data = {table: [] for table in HR_TABLES}
    enterprises, departments, positions, employees, employments = {}, {}, {}, {}, {}
    salary_records, absence_records, plans = set(), set(), set()

    def add(model, **fields) -> int:
        records = data[model.__table__]
        records.append(fields)
        return len(records) - 1

    for row in sheet_rows(book, "Оргструктура"):
        name, industry, region = (row.string(column) for column in range(3))
        department = row.string(3, optional=True)
        title = row.string(4, optional=True)
        if name not in enterprises:
            enterprises[name] = add(Enterprise, name=name, industry=industry, region=region)
        enterprise_id = enterprises[name]
        enterprise = data[Enterprise.__table__][enterprise_id]
        if (enterprise["industry"], enterprise["region"]) != (industry, region):
            raise row.error("У предприятия указаны разные отрасли или регионы.")
        if department is None:
            if title is not None:
                raise row.error("Для должности укажите подразделение.")
            continue
        scope = (name, department)
        if scope not in departments:
            departments[scope] = add(Department, enterprise_id=enterprise_id, name=department)
        if title is not None and (*scope, title) not in positions:
            positions[(*scope, title)] = add(Position, department_id=departments[scope], title=title)

    for row in sheet_rows(book, "Сотрудники"):
        code = row.string(0, identifier=True)
        if code in employees:
            raise row.error("Код сотрудника повторяется.")
        employees[code] = add(Employee, birth_date=row.date(1, optional=True), gender=row.string(2, optional=True))

    for row in sheet_rows(book, "Трудоустройство"):
        code = row.string(0, identifier=True)
        contract = row.string(1, optional=True, identifier=True)
        position = tuple(row.string(column) for column in range(2, 5))
        start, end = row.period(5, 6)
        key = (code, contract, start)
        if key in employments:
            raise row.error("Период трудоустройства с таким кодом, договором и датой начала уже указан.")
        employment_id = add(
            EmploymentHistory, employee_id=row.find(employees, code, "сотрудник"),
            position_id=row.find(positions, position, "должность в оргструктуре"),
            start_date=start, end_date=end, employment_type=row.string(7),
        )
        employments[key] = employment_id
        dismissal = row.date(8, optional=True)
        reason = row.string(9, optional=True)
        voluntary = row.string(10, optional=True)
        if dismissal is not None or reason is not None or voluntary is not None:
            if dismissal is None or dismissal != end or reason is None or voluntary not in {"Да", "Нет"}:
                raise row.error("Укажите дату увольнения, равную дате окончания работы, причину и «Да» или «Нет».")
            add(Dismissal, employment_id=employment_id, dismissal_date=dismissal, reason=reason, voluntary=voluntary == "Да")

    for row in sheet_rows(book, "Оклады"):
        key = (row.string(0, identifier=True), row.string(1, optional=True, identifier=True), row.date(2))
        employment_id = row.find(employments, key, "период трудоустройства")
        start, end = row.period(3, 4)
        salary = row.decimal(5, 2)
        if salary < 0:
            raise row.error("Оклад должен быть неотрицательным.")
        record = (employment_id, start)
        if record in salary_records:
            raise row.error("Для периода трудоустройства уже указан оклад с такой датой начала.")
        salary_records.add(record)
        add(SalaryHistory, employment_id=employment_id, effective_from=start, effective_to=end, salary=salary)

    for row in sheet_rows(book, "Отсутствия"):
        employee_id = row.find(employees, row.string(0, identifier=True), "сотрудник")
        start, end = row.period(1, 2, open_ended=False)
        absence_type = row.string(3)
        record = (employee_id, start, end, absence_type)
        if record in absence_records:
            raise row.error("Запись об отсутствии повторяется.")
        absence_records.add(record)
        add(Absence, employee_id=employee_id, start_date=start, end_date=end, absence_type=absence_type)

    for row in sheet_rows(book, "Планы"):
        enterprise = row.string(0)
        department = row.string(1, optional=True)
        enterprise_id = row.find(enterprises, enterprise, "предприятие")
        department_id = None if department is None else row.find(departments, (enterprise, department), "подразделение")
        metric_code = row.find(METRIC_CODES, row.string(2), "показатель из каталога")
        period = row.date(3)
        if period.day != 1:
            raise row.error("Месяц плана должен быть указан первым числом.")
        key = (enterprise_id, department_id, metric_code, period)
        if key in plans:
            raise row.error("План для этой области, показателя и месяца уже указан.")
        plans.add(key)
        add(
            HRMetricPlan, enterprise_id=enterprise_id, department_id=department_id, metric_code=metric_code,
            period=period, target_value=row.decimal(4, 4),
        )
    if not any(data.values()):
        raise HRImportError("Шаблон не содержит кадровых данных.")
    return data


def replace_hr_data(session: Session, data: dict[Table, list[dict]]) -> dict[str, int]:
    # Serialize imports and other writes while keeping ordinary reads available.
    tables = ", ".join(table.name for table in HR_TABLES)
    session.execute(text(f"LOCK TABLE {tables} IN SHARE ROW EXCLUSIVE MODE"))
    for table in reversed(HR_TABLES):
        session.execute(delete(table))

    inserted_ids: dict[Table, list[int]] = {}
    for table in HR_TABLES:
        rows = data[table]
        if not rows:
            continue
        references = {fk.parent.name: fk.column.table for fk in table.foreign_keys if fk.column.name == "id"}
        # The workbook uses in-memory row indices. Resolve them to database IDs after each parent insert.
        records = [
            {key: inserted_ids[references[key]][value] if key in references and value is not None else value
             for key, value in row.items()}
            for row in rows
        ]
        statement = insert(table).returning(table.c.id, sort_by_parameter_order=True)
        inserted_ids[table] = list(session.scalars(statement, records))
    return {table.name: len(rows) for table, rows in data.items()}
