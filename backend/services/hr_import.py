from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing, suppress
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import BinaryIO
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from defusedxml.common import DefusedXmlException
from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import Table, delete, insert, text
from sqlalchemy.orm import Session

from backend.config import METRICS
from backend.models import (
    Absence,
    Department,
    Dismissal,
    Employee,
    EmploymentHistory,
    Enterprise,
    HRMetricPlan,
    Position,
    SalaryHistory,
)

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
HR_MODELS = (Enterprise, Department, Position, Employee, EmploymentHistory, Dismissal, SalaryHistory, Absence, HRMetricPlan)
HR_TABLES = tuple(model.__table__ for model in HR_MODELS)
suppress_xlsx_errors = suppress(
    BadZipFile,
    InvalidFileException,
    ParseError,
    DefusedXmlException,
    ZlibError,
    EOFError,
    OSError,
    RuntimeError,
    ValueError,
    LookupError,
    TypeError,
    OverflowError,
    AttributeError,
)
type HRData = dict[Table, list[dict]]


class HRImportError(Exception):
    pass


class HRImportTooLarge(HRImportError):
    pass


@dataclass(frozen=True)
class Row:
    sheet: str
    number: int
    values: tuple

    def error(self, message: str) -> HRImportError:
        return HRImportError(f"Лист «{self.sheet}», строка {self.number}: {message}")

    def string(self, column: int, optional: bool = False, identifier: bool = False) -> str | None:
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

    def date(self, column: int, optional: bool = False) -> date | None:
        value = self.values[column]
        if value is None and optional:
            return None
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            with suppress(ValueError):
                return date.fromisoformat(value.strip())
        raise self.error(f"Укажите дату в столбце «{HEADERS[self.sheet][column]}».")

    def period(self, start_column: int, end_column: int, open_ended: bool = True) -> tuple[date, date | None]:
        start = self.date(start_column)
        end = self.date(end_column, optional=open_ended)
        if end is not None and end < start:
            raise self.error("Дата окончания раньше даты начала.")
        return start, end

    def decimal(self, column: int, places: int) -> Decimal:
        value = self.values[column]
        with suppress(InvalidOperation):
            number = Decimal(str(value).strip().replace(",", "."))
            if number.is_finite() and number.copy_abs() < 10 ** (14 - places):
                rounded = number.quantize(Decimal(1).scaleb(-places))
                if rounded == number:
                    return rounded
        raise self.error(f"Укажите число с точностью до {places} знаков в столбце «{HEADERS[self.sheet][column]}».")

    def find[K, V](self, records: dict[K, V], key: K, description: str) -> V:
        if key not in records:
            raise self.error(f"В файле не найдена связанная запись: {description}.")
        return records[key]


def read_cells(book: Workbook, sheet: str) -> Iterator[tuple]:
    if sheet not in book.sheetnames:
        raise HRImportError(f"Отсутствует лист «{sheet}».")
    with suppress_xlsx_errors:
        worksheet = book[sheet]
        worksheet.reset_dimensions()
        yield from worksheet.iter_rows()
        return
    raise HRImportError(f"Не удалось прочитать лист «{sheet}».")


def sheet_rows(book: Workbook, sheet: str) -> Iterator[Row]:
    headers = HEADERS[sheet]
    rows = read_cells(book, sheet)
    header = tuple(cell.value for cell in next(rows, ()))
    if header[: len(headers)] != headers or any(value is not None for value in header[len(headers) :]):
        raise HRImportError(f"Лист «{sheet}»: заголовки столбцов должны совпадать с шаблоном.")

    for number, cells in enumerate(rows, start=2):
        if number > MAX_SHEET_ROWS + 1:
            raise HRImportTooLarge(f"Лист «{sheet}» превышает лимит в {MAX_SHEET_ROWS} строк данных.")
        values = tuple(cell.value for cell in cells)
        if all(value is None or (isinstance(value, str) and not value.strip()) for value in values):
            continue
        row = Row(sheet, number, values + (None,) * (len(headers) - len(values)))
        if any(value is not None for value in values[len(headers) :]):
            raise row.error("Лишние столбцы за пределами шаблона.")
        if any(cell.data_type in {"f", "e"} for cell in cells):
            raise row.error("Используйте значения без формул и ошибок Excel.")
        yield row


def open_workbook(file: BinaryIO) -> Workbook:
    file.seek(0, 2)
    if file.tell() > MAX_UPLOAD_SIZE:
        raise HRImportTooLarge("Размер XLSX превышает 10 МБ.")
    file.seek(0)
    with suppress_xlsx_errors:
        with ZipFile(file) as archive:
            if sum(part.file_size for part in archive.infolist()) > MAX_UNPACKED_SIZE:
                raise HRImportTooLarge("Распакованный XLSX превышает 100 МБ.")
        file.seek(0)
        return load_workbook(file, read_only=True, keep_links=False)
    raise HRImportError("Не удалось прочитать XLSX. Загрузите заполненный шаблон.")


def parse_workbook(file: BinaryIO) -> HRData:
    with closing(open_workbook(file)) as book:
        return WorkbookData().read(book)


class WorkbookData:
    def __init__(self) -> None:
        self.records: HRData = {table: [] for table in HR_TABLES}
        self.enterprises: dict[str, int] = {}
        self.departments: dict[tuple[str, str], int] = {}
        self.positions: dict[tuple[str, str, str], int] = {}
        self.employees: dict[str, int] = {}
        self.employments: dict[tuple[str, str | None, date], int] = {}

    def read(self, book: Workbook) -> HRData:
        self.read_structure(book)
        self.read_employees(book)
        self.read_employments(book)
        self.read_salaries(book)
        self.read_absences(book)
        self.read_plans(book)
        if not any(self.records.values()):
            raise HRImportError("Шаблон не содержит кадровых данных.")
        return self.records

    def add(self, model, fields: dict) -> int:
        records = self.records[model.__table__]
        records.append(fields)
        return len(records) - 1

    def read_structure(self, book: Workbook) -> None:
        for row in sheet_rows(book, "Оргструктура"):
            name, industry, region = (row.string(column) for column in range(3))
            department = row.string(3, optional=True)
            title = row.string(4, optional=True)
            if name not in self.enterprises:
                self.enterprises[name] = self.add(Enterprise, {"name": name, "industry": industry, "region": region})
            enterprise_id = self.enterprises[name]
            enterprise = self.records[Enterprise.__table__][enterprise_id]
            if (enterprise["industry"], enterprise["region"]) != (industry, region):
                raise row.error("У предприятия указаны разные отрасли или регионы.")
            if department is None:
                if title is not None:
                    raise row.error("Для должности укажите подразделение.")
                continue
            scope = (name, department)
            if scope not in self.departments:
                self.departments[scope] = self.add(Department, {"enterprise_id": enterprise_id, "name": department})
            position = (name, department, title)
            if title is not None and position not in self.positions:
                self.positions[position] = self.add(Position, {"department_id": self.departments[scope], "title": title})

    def read_employees(self, book: Workbook) -> None:
        for row in sheet_rows(book, "Сотрудники"):
            code = row.string(0, identifier=True)
            if code in self.employees:
                raise row.error("Код сотрудника повторяется.")
            self.employees[code] = self.add(
                Employee, {"birth_date": row.date(1, optional=True), "gender": row.string(2, optional=True)}
            )

    def read_employments(self, book: Workbook) -> None:
        for row in sheet_rows(book, "Трудоустройство"):
            code = row.string(0, identifier=True)
            contract = row.string(1, optional=True, identifier=True)
            position = tuple(row.string(column) for column in range(2, 5))
            start, end = row.period(5, 6)
            key = (code, contract, start)
            if key in self.employments:
                raise row.error("Период трудоустройства с таким кодом, договором и датой начала уже указан.")
            employment_id = self.add(
                EmploymentHistory,
                {
                    "employee_id": row.find(self.employees, code, "сотрудник"),
                    "position_id": row.find(self.positions, position, "должность в оргструктуре"),
                    "start_date": start,
                    "end_date": end,
                    "employment_type": row.string(7),
                },
            )
            self.employments[key] = employment_id
            dismissal = row.date(8, optional=True)
            reason = row.string(9, optional=True)
            voluntary = row.string(10, optional=True)
            if dismissal is None and reason is None and voluntary is None:
                continue
            if dismissal is None or dismissal != end or reason is None or voluntary not in {"Да", "Нет"}:
                raise row.error("Укажите дату увольнения, равную дате окончания работы, причину и «Да» или «Нет».")
            self.add(
                Dismissal,
                {"employment_id": employment_id, "dismissal_date": dismissal, "reason": reason, "voluntary": voluntary == "Да"},
            )

    def read_salaries(self, book: Workbook) -> None:
        seen = set()
        for row in sheet_rows(book, "Оклады"):
            key = (row.string(0, identifier=True), row.string(1, optional=True, identifier=True), row.date(2))
            employment_id = row.find(self.employments, key, "период трудоустройства")
            start, end = row.period(3, 4)
            salary = row.decimal(5, 2)
            if salary < 0:
                raise row.error("Оклад должен быть неотрицательным.")
            employment = self.records[EmploymentHistory.__table__][employment_id]
            if (end is not None and end < employment["start_date"]) or (
                employment["end_date"] is not None and start > employment["end_date"]
            ):
                raise row.error("Оклад не действует ни в один день указанного трудоустройства.")
            record = (employment_id, start)
            if record in seen:
                raise row.error("Для периода трудоустройства уже указан оклад с такой датой начала.")
            seen.add(record)
            self.add(
                SalaryHistory, {"employment_id": employment_id, "effective_from": start, "effective_to": end, "salary": salary}
            )

    def read_absences(self, book: Workbook) -> None:
        seen = set()
        for row in sheet_rows(book, "Отсутствия"):
            employee_id = row.find(self.employees, row.string(0, identifier=True), "сотрудник")
            start, end = row.period(1, 2, open_ended=False)
            absence_type = row.string(3)
            record = (employee_id, start, end, absence_type)
            if record in seen:
                raise row.error("Запись об отсутствии повторяется.")
            seen.add(record)
            self.add(Absence, {"employee_id": employee_id, "start_date": start, "end_date": end, "absence_type": absence_type})

    def read_plans(self, book: Workbook) -> None:
        seen = set()
        for row in sheet_rows(book, "Планы"):
            enterprise = row.string(0)
            department = row.string(1, optional=True)
            enterprise_id = row.find(self.enterprises, enterprise, "предприятие")
            department_id = (
                None if department is None else row.find(self.departments, (enterprise, department), "подразделение")
            )
            metric_code = row.find(METRIC_CODES, row.string(2), "показатель из каталога")
            period = row.date(3)
            if period.day != 1:
                raise row.error("Месяц плана должен быть указан первым числом.")
            key = (enterprise_id, department_id, metric_code, period)
            if key in seen:
                raise row.error("План для этой области, показателя и месяца уже указан.")
            seen.add(key)
            self.add(
                HRMetricPlan,
                {
                    "enterprise_id": enterprise_id,
                    "department_id": department_id,
                    "metric_code": metric_code,
                    "period": period,
                    "target_value": row.decimal(4, 4),
                },
            )


def replace_hr_data(session: Session, data: HRData) -> dict[str, int]:
    tables = ", ".join(table.name for table in HR_TABLES)
    session.execute(text(f"LOCK TABLE {tables} IN SHARE ROW EXCLUSIVE MODE"))
    for table in reversed(HR_TABLES):
        session.execute(delete(table))

    inserted_ids: dict[Table, list[int]] = {}
    for table in HR_TABLES:
        rows = data[table]
        if not rows:
            continue
        records = [row.copy() for row in rows] if table.foreign_keys else rows
        for fk in table.foreign_keys:
            if fk.column.name != "id":
                continue
            field = fk.parent.name
            for record in records:
                if record[field] is not None:
                    record[field] = inserted_ids[fk.column.table][record[field]]
        statement = insert(table).returning(table.c.id, sort_by_parameter_order=True)
        inserted_ids[table] = list(session.scalars(statement, records))
    return {table.name: len(rows) for table, rows in data.items()}
