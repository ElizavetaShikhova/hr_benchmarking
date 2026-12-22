from datetime import date
from decimal import Decimal
from io import BytesIO
from zipfile import ZipFile

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, select

from backend.constants.hr_import import HEADERS
from backend.models import Dismissal, EmploymentHistory, Enterprise, SalaryHistory
from backend.services import hr_import

PATH = "/api/v1/data/import"


def upload(client, book):
    file = BytesIO()
    book.save(file)
    return client.post(PATH, files={"file": ("hr.xlsx", file.getvalue())})


def fill(sheet, values, row=2):
    for column, value in enumerate(values, start=1):
        sheet.cell(row, column).value = value


def fill_example(book):
    started = date(2026, 1, 1)
    ended = date(2026, 2, 1)
    fill(book["Оргструктура"], ("Импорт", "Промышленность", "Регион", "Отдел", "Инженер"))
    fill(book["Сотрудники"], ("001", None, None))
    fill(
        book["Трудоустройство"],
        ("001", None, "Импорт", "Отдел", "Инженер", started, ended, "Основная", ended, "Причина", "Нет"),
    )
    fill(book["Оклады"], ("001", None, started, started, None, 55000.25))
    fill(book["Отсутствия"], ("001", started, started, "Отпуск"))
    fill(book["Планы"], ("Импорт", "Отдел", "Численность на дату", started, 1))
    fill(book["Планы"], ("Импорт", None, "Численность на дату", started, 2), row=3)


@pytest.fixture
def book():
    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, headers in HEADERS.items():
        workbook.create_sheet(name).append(headers)
    fill_example(workbook)
    return workbook


def test_xlsx_import_replaces_hr_data_atomically(auth_client, session, authorized_user, conversation, hr_template):
    book = load_workbook(hr_template)
    fill_example(book)
    assert upload(auth_client, book).status_code == 403
    authorized_user.role = "admin"
    session.flush()
    response = upload(auth_client, book)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "enterprises": 1,
        "departments": 1,
        "positions": 1,
        "employees": 1,
        "employment_history": 1,
        "dismissals": 1,
        "salary_history": 1,
        "absences": 1,
        "hr_metric_plans": 2,
    }
    assert session.scalars(select(Enterprise.name)).all() == ["Импорт"]
    assert session.scalar(select(SalaryHistory.salary)) == Decimal("55000.25")
    assert session.scalar(select(Dismissal.voluntary)) is False

    book["Оклады"]["A2"] = "missing"
    response = upload(auth_client, book)
    assert response.status_code == 422
    assert "«Оклады», строка 2" in response.json()["detail"]
    assert session.scalar(select(SalaryHistory.salary)) == Decimal("55000.25")

    replacement = load_workbook(hr_template)
    assert upload(auth_client, replacement).status_code == 422
    fill(replacement["Оргструктура"], ("Новый набор", "Промышленность", "Регион"))
    fill(replacement["Оргструктура"], ("Новый набор", "Торговля", "Урал", "Отдел"), row=3)
    response = upload(auth_client, replacement)
    assert response.status_code == 200, response.text
    assert response.json()["employees"] == 0
    assert response.json()["departments"] == 1
    enterprise = session.scalars(select(Enterprise)).one()
    assert (enterprise.name, enterprise.industry, enterprise.region) == ("Новый набор", "Промышленность", "Регион")
    assert session.scalar(select(func.count()).select_from(EmploymentHistory)) == 0
    assert session.scalar(select(func.count()).select_from(SalaryHistory)) == 0
    assert auth_client.get("/api/v1/auth/me").status_code == 200
    assert auth_client.get(f"/api/v1/conversations/{conversation.id}").status_code == 200


@pytest.mark.parametrize(
    ("sheet", "cell", "value"),
    [
        ("Сотрудники", "A3", "001"),
        ("Сотрудники", "B2", "2026-02-29"),
        ("Оргструктура", "F2", "лишняя колонка"),
        ("Трудоустройство", "I2", date(2026, 2, 2)),
        ("Оклады", "F2", "1e1000000"),
        ("Оклады", "F2", "12,345"),
        ("Оклады", "F2", -1),
        ("Оклады", "F2", "=1+2"),
        ("Оклады", "D2", date(2026, 2, 2)),
        ("Отсутствия", "C2", date(2025, 12, 31)),
        ("Планы", "D2", date(2026, 1, 2)),
        ("Планы", "B3", "Отдел"),
    ],
)
def test_bad_row_preserves_previous_data(auth_client, authorized_user, session, book, sheet, cell, value):
    authorized_user.role = "admin"
    book[sheet][cell] = value
    response = upload(auth_client, book)
    assert response.status_code == 422
    assert f"«{sheet}», строка {cell[1:]}" in response.json()["detail"]
    assert set(session.scalars(select(Enterprise.name))) == {"Север", "Юг"}


def test_import_links_parallel_contracts_to_their_own_salaries(auth_client, authorized_user, book):
    authorized_user.role = "super_admin"
    day = "2026-01-01"
    fill(book["Трудоустройство"], ("001", 2, "Импорт", "Отдел", "Инженер", day, None, "Вторая"), row=3)
    fill(book["Оклады"], ("001", "2", day, day, None, "10500,70"), row=3)
    response = upload(auth_client, book)
    assert response.status_code == 200, response.text
    enterprise = auth_client.get("/api/v1/enterprises").json()[0]
    params = {"enterprise_id": enterprise["id"], "date_to": day}
    for metric, expected in [("headcount", 1), ("average_salary", 65500.95)]:
        result = auth_client.get(f"/api/v1/metrics/{metric}", params=params)
        assert result.json()["value"] == expected


def test_missing_sheet_or_wrong_header_prevents_replacement(auth_client, authorized_user, book, session):
    authorized_user.role = "admin"
    book["Сотрудники"]["A1"] = "Номер"
    response = upload(auth_client, book)
    assert response.status_code == 422 and "заголовки" in response.json()["detail"]
    del book["Сотрудники"]
    response = upload(auth_client, book)
    assert response.status_code == 422 and "Отсутствует лист" in response.json()["detail"]
    assert set(session.scalars(select(Enterprise.name))) == {"Север", "Юг"}


def test_unreadable_workbook_returns_validation_error(auth_client, authorized_user, hr_template, session):
    authorized_user.role = "admin"
    damaged = BytesIO()
    with ZipFile(hr_template) as template, ZipFile(damaged, "w") as archive:
        for name in template.namelist():
            content = template.read(name)
            if name == "xl/worksheets/sheet2.xml":
                content = content[:-20]
            archive.writestr(name, content)

    for data in (b"broken", damaged.getvalue()):
        response = auth_client.post(PATH, files={"file": ("hr.xlsx", data)})
        assert response.status_code == 422
        assert "Не удалось прочитать XLSX" in response.json()["detail"]
    assert set(session.scalars(select(Enterprise.name))) == {"Север", "Юг"}


@pytest.mark.parametrize("limit", ["MAX_UPLOAD_SIZE", "MAX_UNPACKED_SIZE", "MAX_SHEET_ROWS"])
def test_import_size_limits(auth_client, authorized_user, book, monkeypatch, limit):
    authorized_user.role = "admin"
    monkeypatch.setattr(hr_import, limit, 1)
    assert upload(auth_client, book).status_code == 413
