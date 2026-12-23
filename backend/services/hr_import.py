from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import BinaryIO
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from fastapi import HTTPException
from openpyxl import Workbook, load_workbook
from sqlalchemy import Table, delete, insert, text
from sqlalchemy.orm import Session

from backend.api.schemas import dates_in_order
from backend.constants.hr_import import HEADERS, HR_TABLES, MAX_SHEET_ROWS, MAX_UNPACKED_SIZE, MAX_UPLOAD_SIZE, METRIC_CODES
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

type HRData = dict[Table, list[dict]]


@dataclass(frozen=True)
class Row:
    sheet: str
    number: int
    values: tuple

    def invalid(self, message: str) -> HTTPException:
        return HTTPException(status_code=422, detail=f"Лист «{self.sheet}», строка {self.number}: {message}")

    def check_unique(self, seen: set, key: tuple) -> None:
        if key in seen:
            raise self.invalid("Такая запись уже есть на листе.")
        seen.add(key)

    def string(self, column: int, optional: bool = False, identifier: bool = False) -> str | None:
        value = self.values[column]
        if identifier and type(value) is int:
            value = str(value)
        if isinstance(value, str):
            value = value.strip() or None
        if value is None and optional:
            return None
        if not isinstance(value, str) or "\x00" in value:
            raise self.invalid(f"Укажите текст в столбце «{HEADERS[self.sheet][column]}».")
        return value

    def read_date(self, column: int, optional: bool = False) -> date | None:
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
        raise self.invalid(f"Укажите дату в столбце «{HEADERS[self.sheet][column]}».")

    def period(self, start_column: int, end_column: int, open_ended: bool = True) -> tuple[date, date | None]:
        start = self.read_date(start_column)
        end = self.read_date(end_column, optional=open_ended)
        if not dates_in_order(start, end):
            raise self.invalid("Дата окончания раньше даты начала.")
        return start, end

    def decimal(self, column: int, places: int) -> Decimal:
        value = self.values[column]
        with suppress(InvalidOperation):
            number = Decimal(str(value).strip().replace(",", "."))
            if number.is_finite() and number.copy_abs() < 10 ** (14 - places):
                rounded = number.quantize(Decimal(1).scaleb(-places))
                if rounded == number:
                    return rounded
        raise self.invalid(f"Укажите число с точностью до {places} знаков в столбце «{HEADERS[self.sheet][column]}».")

    def find[K, V](self, records: dict[K, V], key: K, description: str) -> V:
        if key not in records:
            raise self.invalid(f"В файле не найдена связанная запись: {description}.")
        return records[key]


@contextmanager
def reading_xlsx() -> Iterator[None]:
    with suppress(
        BadZipFile, ZlibError, ParseError, EOFError, OSError, RuntimeError, ValueError, LookupError, TypeError, OverflowError
    ):
        yield
        return
    raise HTTPException(status_code=422, detail="Не удалось прочитать XLSX. Загрузите заполненный шаблон.")


def read_cells(book: Workbook, sheet: str) -> Iterator[tuple]:
    if sheet not in book.sheetnames or book[sheet] not in book.worksheets:
        raise HTTPException(status_code=422, detail=f"Отсутствует лист «{sheet}».")
    with reading_xlsx():
        worksheet = book[sheet]
        worksheet.reset_dimensions()
        yield from worksheet.iter_rows()


def sheet_rows(book: Workbook, sheet: str) -> Iterator[Row]:
    rows = read_cells(book, sheet)
    headers = HEADERS[sheet]
    header = tuple(cell.value for cell in next(rows, ()))
    if header[: len(headers)] != headers or any(value is not None for value in header[len(headers) :]):
        raise HTTPException(status_code=422, detail=f"Лист «{sheet}»: заголовки столбцов должны совпадать с шаблоном.")

    for number, cells in enumerate(rows, start=2):
        if number > MAX_SHEET_ROWS + 1:
            raise HTTPException(status_code=413, detail=f"Лист «{sheet}» превышает лимит в {MAX_SHEET_ROWS} строк данных.")
        values = tuple(cell.value for cell in cells)
        if all(value is None or (isinstance(value, str) and not value.strip()) for value in values):
            continue
        row = Row(sheet, number, values + (None,) * (len(headers) - len(values)))
        if any(value is not None for value in values[len(headers) :]):
            raise row.invalid("Лишние столбцы за пределами шаблона.")
        if any(cell.data_type in {"f", "e"} for cell in cells):
            raise row.invalid("Используйте значения без формул и ошибок Excel.")
        yield row


def parse_workbook(file: BinaryIO) -> HRData:
    file.seek(0, 2)
    if file.tell() > MAX_UPLOAD_SIZE:
        raise HTTPException(status_code=413, detail="Размер XLSX превышает 10 МБ.")
    file.seek(0)
    with reading_xlsx():
        with ZipFile(file) as archive:
            if sum(part.file_size for part in archive.infolist()) > MAX_UNPACKED_SIZE:
                raise HTTPException(status_code=413, detail="Распакованный XLSX превышает 100 МБ.")
        book = load_workbook(file, read_only=True, keep_links=False)
    with closing(book):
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
            raise HTTPException(status_code=422, detail="Шаблон не содержит кадровых данных.")
        return self.records

    def add(self, model, fields: dict) -> int:
        records = self.records[model.__table__]
        records.append(fields)
        return len(records) - 1

    def read_structure(self, book: Workbook) -> None:
        for row in sheet_rows(book, "Оргструктура"):
            name = row.string(0)
            department = row.string(3, optional=True)
            title = row.string(4, optional=True)
            if name not in self.enterprises:
                fields = {"name": name, "industry": row.string(1), "region": row.string(2)}
                self.enterprises[name] = self.add(Enterprise, fields)
            if department is None:
                if title is not None:
                    raise row.invalid("Для должности укажите подразделение.")
                continue
            scope = (name, department)
            if scope not in self.departments:
                self.departments[scope] = self.add(Department, {"enterprise_id": self.enterprises[name], "name": department})
            position = (name, department, title)
            if title is not None and position not in self.positions:
                self.positions[position] = self.add(Position, {"department_id": self.departments[scope], "title": title})

    def read_employees(self, book: Workbook) -> None:
        for row in sheet_rows(book, "Сотрудники"):
            code = row.string(0, identifier=True)
            if code in self.employees:
                raise row.invalid("Код сотрудника повторяется.")
            self.employees[code] = self.add(
                Employee, {"birth_date": row.read_date(1, optional=True), "gender": row.string(2, optional=True)}
            )

    def read_employments(self, book: Workbook) -> None:
        for row in sheet_rows(book, "Трудоустройство"):
            code = row.string(0, identifier=True)
            contract = row.string(1, optional=True, identifier=True)
            position = tuple(row.string(column) for column in range(2, 5))
            start, end = row.period(5, 6)
            key = (code, contract, start)
            if key in self.employments:
                raise row.invalid("Период трудоустройства с таким кодом, договором и датой начала уже указан.")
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
            dismissal = row.read_date(8, optional=True)
            reason = row.string(9, optional=True)
            voluntary = row.string(10, optional=True)
            if dismissal is None and reason is None and voluntary is None:
                continue
            if dismissal is None or dismissal != end or reason is None or voluntary not in {"Да", "Нет"}:
                raise row.invalid("Укажите дату увольнения, равную дате окончания работы, причину и «Да» или «Нет».")
            self.add(
                Dismissal,
                {"employment_id": employment_id, "dismissal_date": dismissal, "reason": reason, "voluntary": voluntary == "Да"},
            )

    def read_salaries(self, book: Workbook) -> None:
        seen = set()
        for row in sheet_rows(book, "Оклады"):
            key = (row.string(0, identifier=True), row.string(1, optional=True, identifier=True), row.read_date(2))
            employment_id = row.find(self.employments, key, "период трудоустройства")
            start, end = row.period(3, 4)
            salary = row.decimal(5, 2)
            if salary < 0:
                raise row.invalid("Оклад должен быть неотрицательным.")
            employment = self.records[EmploymentHistory.__table__][employment_id]
            if not dates_in_order(employment["start_date"], end) or not dates_in_order(start, employment["end_date"]):
                raise row.invalid("Оклад не действует ни в один день указанного трудоустройства.")
            row.check_unique(seen, (employment_id, start))
            self.add(
                SalaryHistory, {"employment_id": employment_id, "effective_from": start, "effective_to": end, "salary": salary}
            )

    def read_absences(self, book: Workbook) -> None:
        seen = set()
        for row in sheet_rows(book, "Отсутствия"):
            employee_id = row.find(self.employees, row.string(0, identifier=True), "сотрудник")
            start, end = row.period(1, 2, open_ended=False)
            absence_type = row.string(3)
            row.check_unique(seen, (employee_id, start, end, absence_type))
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
            period = row.read_date(3)
            if period.day != 1:
                raise row.invalid("Месяц плана должен быть указан первым числом.")
            row.check_unique(seen, (enterprise_id, department_id, metric_code, period))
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
