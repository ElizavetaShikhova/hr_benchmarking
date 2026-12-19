import posixpath
from xml.etree import ElementTree
from zipfile import ZipFile
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend import config
from backend.api.routes import HR_DATA_TEMPLATE
from backend.database import get_session
from backend.main import app
from backend.models import AuthSession, User


PATH = "/api/v1/data/template"
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
XML_NS = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


@pytest.fixture
def template_client(monkeypatch):
    session = Mock(spec=Session)
    monkeypatch.setitem(app.dependency_overrides, get_session, lambda: session)
    with TestClient(app) as client:
        yield client, session


def cell_value(cell, shared_strings):
    value = cell.findtext("x:v", namespaces=XML_NS)
    if cell.get("t") == "s":
        return shared_strings[int(value)] if value is not None else ""
    if cell.get("t") == "inlineStr":
        return "".join(node.text or "" for node in cell.findall(".//x:t", XML_NS))
    return value or ""


def test_template_has_separate_empty_business_sheets():
    expected_headers = {
        "Оргструктура": ["Предприятие", "Отрасль", "Регион", "Подразделение", "Должность"],
        "Сотрудники": ["Код сотрудника", "Дата рождения", "Пол"],
        "Трудоустройство": [
            "Код сотрудника", "Номер договора", "Предприятие", "Подразделение", "Должность",
            "Дата начала работы", "Дата окончания работы", "Вид занятости",
            "Дата увольнения", "Причина увольнения", "Добровольное увольнение",
        ],
        "Оклады": [
            "Код сотрудника", "Номер договора", "Дата начала работы",
            "Дата начала действия оклада", "Дата окончания действия оклада", "Оклад, руб.",
        ],
        "Отсутствия": [
            "Код сотрудника", "Дата начала отсутствия", "Дата окончания отсутствия", "Вид отсутствия",
        ],
        "Планы": ["Предприятие", "Подразделение", "Показатель плана", "Месяц плана", "Плановое значение"],
    }

    with ZipFile(HR_DATA_TEMPLATE) as archive:
        assert archive.testzip() is None
        book = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        sheets = book.findall("x:sheets/x:sheet", XML_NS)
        assert [sheet.get("name") for sheet in sheets] == [*expected_headers, "Инструкция"]
        relationships = ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        targets = {relation.get("Id"): relation.get("Target") for relation in relationships}
        shared_strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            strings = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
            shared_strings = [
                "".join(node.text or "" for node in item.findall(".//x:t", XML_NS))
                for item in strings.findall("x:si", XML_NS)
            ]

        for sheet in sheets:
            target = targets[sheet.get(REL_ID)]
            part = target.lstrip("/") if target.startswith("/") else posixpath.join("xl", target)
            worksheet = ElementTree.fromstring(archive.read(part))
            rows = worksheet.findall("x:sheetData/x:row", XML_NS)
            assert worksheet.find(".//x:f", XML_NS) is None
            name = sheet.get("name")
            if name == "Инструкция":
                guide_values = {cell_value(cell, shared_strings) for row in rows for cell in row}
                assert {metric["name"] for metric in config.METRICS} <= guide_values
                continue

            header = rows[0]
            assert header.get("r") == "1"
            assert [cell.get("r") for cell in header] == [
                f"{chr(65 + index)}1" for index in range(len(expected_headers[name]))
            ]
            assert [cell_value(cell, shared_strings) for cell in header] == expected_headers[name]
            assert all(not cell_value(cell, shared_strings) for row in rows[1:] for cell in row)


@pytest.mark.parametrize("role", ["user", "admin", "super_admin"])
def test_authenticated_users_can_download_template(template_client, role):
    client, session = template_client
    session.scalar.return_value = AuthSession(user=User(role=role))
    response = client.get(PATH, headers={"Authorization": "Bearer test-token"})

    assert response.status_code == 200
    assert response.headers["content-type"] == XLSX_MEDIA_TYPE
    assert response.headers["content-disposition"] == 'attachment; filename="hr_data_template.xlsx"'
    assert response.content == HR_DATA_TEMPLATE.read_bytes()
    session.scalar.assert_called_once()


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer invalid-token"}])
def test_template_requires_authentication(template_client, headers):
    client, session = template_client
    session.scalar.return_value = None

    response = client.get(PATH, headers=headers)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_openapi_describes_xlsx_download():
    operation = app.openapi()["paths"][PATH]["get"]
    assert operation["security"] == [{"BearerAuth": []}]
    assert operation["responses"]["200"]["content"] == {
        XLSX_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}},
    }
