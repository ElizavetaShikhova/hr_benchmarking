from contextlib import closing
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook

from backend.constants.hr_import import HEADERS
from backend.constants.metrics import METRICS
from backend.main import app

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PATH = "/api/v1/data/template"


def test_template_has_separate_empty_business_sheets(hr_template):
    with ZipFile(hr_template) as archive:
        assert archive.testzip() is None
    with closing(load_workbook(hr_template, read_only=True)) as book:
        assert book.sheetnames == list(HEADERS) + ["Инструкция"]
        for name, headers in HEADERS.items():
            rows = book[name].values
            assert next(rows) == headers
            assert all(value is None for row in rows for value in row)

        guide = {cell.value for row in book["Инструкция"] for cell in row}
        assert {metric["name"] for metric in METRICS} <= guide
        assert not any(isinstance(value, str) and value.startswith("=") for value in guide)


@pytest.mark.parametrize("role", ["user", "admin", "super_admin"])
def test_authenticated_users_can_download_template(auth_client, authorized_user, hr_template, role):
    authorized_user.role = role
    response = auth_client.get(PATH)

    assert response.status_code == 200
    assert response.headers["content-type"] == XLSX_MEDIA_TYPE
    assert response.headers["content-disposition"] == 'attachment; filename="hr_data_template.xlsx"'
    assert response.content == hr_template.read_bytes()


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer invalid-token"}])
def test_template_requires_authentication(client, headers):
    response = client.get(PATH, headers=headers)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_openapi_describes_xlsx_download():
    operation = app.openapi()["paths"][PATH]["get"]
    assert operation["security"] == [{"BearerAuth": []}]
    assert operation["responses"]["200"]["content"] == {XLSX_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}}}
