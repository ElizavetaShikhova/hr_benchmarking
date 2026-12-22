import sys
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend import manage_users
from backend.constants.app import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH
from backend.models import AuthSession, Conversation, User, UserRole, password_hasher

OWNER_EMAIL = "owner@example.com"
OWNER_PASSWORD = "owner test passphrase"
EMPLOYEE_EMAIL = "employee@example.com"
EMPLOYEE_PASSWORD = "employee test passphrase"
USERS = "/api/v1/users"
ME = "/api/v1/auth/me"


def login(client: TestClient, email: str, password: str):
    return client.post("/api/v1/auth/login", json={"email": email, "password": password})


def auth_headers(client: TestClient, email: str, password: str, role: UserRole = "user") -> dict[str, str]:
    response = login(client, email, password)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["role"] == role
    return {"Authorization": f"Bearer {payload['access_token']}"}


@pytest.fixture
def owner(client: TestClient, session: Session) -> dict[str, str]:
    assert manage_users.bootstrap_super_admin(session, OWNER_EMAIL, OWNER_PASSWORD) is None
    session.flush()
    return auth_headers(client, OWNER_EMAIL, OWNER_PASSWORD, role="super_admin")


def test_super_admin_manages_accounts(client: TestClient, session: Session, owner: dict[str, str]) -> None:
    owner_profile = client.get(ME, headers=owner).json()
    assert owner_profile["role"] == "super_admin"
    assert client.get(USERS, headers=owner).json() == [owner_profile | {"is_active": True}]

    password_hash = password_hasher.hash(EMPLOYEE_PASSWORD)
    body = {"email": EMPLOYEE_EMAIL.upper(), "password_hash": password_hash, "role": "user"}
    created = client.post(USERS, json=body, headers=owner)
    assert created.status_code == 201, created.text
    user = created.json()
    user_path = f"{USERS}/{user['id']}"
    assert user["email"] == EMPLOYEE_EMAIL and user["role"] == "user"
    assert "password_hash" not in user and session.get(User, user["id"]).password_hash == password_hash
    assert client.post(USERS, json=body | {"email": EMPLOYEE_EMAIL}, headers=owner).status_code == 409

    employee = auth_headers(client, EMPLOYEE_EMAIL, EMPLOYEE_PASSWORD)
    chat = client.post("/api/v1/conversations", headers=employee).json()
    assert client.patch(f"{user_path}/role", json={"role": "admin"}, headers=owner).json()["role"] == "admin"
    assert client.get(ME, headers=employee).json()["role"] == "admin"
    assert client.patch(f"{user_path}/role", json={"role": "user"}, headers=owner).json()["role"] == "user"
    assert client.get(ME, headers=employee).json()["role"] == "user"

    new_password = "changed employee passphrase"
    new_hash = password_hasher.hash(new_password)
    assert client.patch(f"{user_path}/password", json={"password_hash": new_hash}, headers=owner).status_code == 204
    assert client.get(ME, headers=employee).status_code == 401
    assert login(client, EMPLOYEE_EMAIL, EMPLOYEE_PASSWORD).status_code == 401
    employee = auth_headers(client, EMPLOYEE_EMAIL, new_password)

    assert client.delete(user_path, headers=owner).status_code == 204
    assert client.get(ME, headers=employee).status_code == 401
    assert session.get(User, user["id"]) is None
    assert session.get(Conversation, chat["id"]).user_id is None
    assert client.delete(user_path, headers=owner).status_code == 404
    assert client.post(USERS, json=body, headers=owner).status_code == 201
    new_account = auth_headers(client, EMPLOYEE_EMAIL, EMPLOYEE_PASSWORD)
    assert client.get("/api/v1/conversations", headers=new_account).json() == []
    assert client.get(f"/api/v1/conversations/{chat['id']}", headers=new_account).status_code == 404


def test_super_admin_promotes_user_by_email(client: TestClient, owner: dict[str, str]) -> None:
    password_hash = password_hasher.hash(EMPLOYEE_PASSWORD)
    created = client.post(
        USERS, json={"email": EMPLOYEE_EMAIL, "password_hash": password_hash, "role": "user"}, headers=owner,
    )
    assert created.status_code == 201
    employee = auth_headers(client, EMPLOYEE_EMAIL, EMPLOYEE_PASSWORD)
    path = f"{USERS}/admin"
    body = {"email": EMPLOYEE_EMAIL.upper()}
    assert client.post(path, json=body).status_code == 401
    assert client.post(path, json=body, headers=employee).status_code == 403

    response = client.post(path, json=body, headers=owner)
    assert response.status_code == 200
    assert response.json() == created.json() | {"role": "admin"}
    assert client.get(ME, headers=employee).json()["role"] == "admin"

    for email, code, detail in [
        (EMPLOYEE_EMAIL, 409, "Этот пользователь уже администратор."),
        (OWNER_EMAIL, 409, "Этот пользователь уже суперадминистратор."),
        ("missing@example.com", 404, "Пользователь с такой почтой не найден."),
    ]:
        response = client.post(path, json={"email": email}, headers=owner)
        assert response.status_code == code
        assert response.json() == {"detail": detail}


@pytest.mark.parametrize("role", ["admin", "user"])
def test_other_roles_cannot_manage_users(client: TestClient, owner: dict[str, str], role: str) -> None:
    password_hash = password_hasher.hash(EMPLOYEE_PASSWORD)
    body = {"email": EMPLOYEE_EMAIL, "password_hash": password_hash, "role": role}
    created = client.post(USERS, json=body, headers=owner)
    assert created.status_code == 201
    user_path = f"{USERS}/{created.json()['id']}"
    headers = auth_headers(client, EMPLOYEE_EMAIL, EMPLOYEE_PASSWORD, role=role)
    assert client.get("/api/v1/metrics", headers=headers).status_code == 200
    assert client.get("/api/v1/conversations", headers=headers).status_code == 200
    assert client.get(USERS).status_code == 401
    assert client.get(USERS, headers=headers).status_code == 403
    assert client.post(USERS, json=body, headers=headers).status_code == 403
    assert client.patch(f"{user_path}/role", json={"role": "admin"}, headers=headers).status_code == 403
    assert client.patch(f"{user_path}/password", json={"password_hash": password_hash}, headers=headers).status_code == 403
    assert client.delete(user_path, headers=headers).status_code == 403


def test_super_admin_is_unique_and_protected(client: TestClient, session: Session, owner: dict[str, str]) -> None:
    owner_path = f"{USERS}/{client.get(ME, headers=owner).json()['id']}"
    assert client.delete(owner_path, headers=owner).status_code == 403
    assert client.patch(f"{owner_path}/role", json={"role": "admin"}, headers=owner).status_code == 403
    assert client.patch(f"{owner_path}/role", json={"role": "super_admin"}, headers=owner).status_code == 422
    password_hash = password_hasher.hash(EMPLOYEE_PASSWORD)
    input_data = {"email": EMPLOYEE_EMAIL, "password_hash": password_hash, "role": "super_admin"}
    response = client.post(USERS, json=input_data, headers=owner)
    assert response.status_code == 422 and password_hash not in response.text

    response = client.patch(f"{owner_path}/role", json={"role": "admin", "password_hash": password_hash}, headers=owner)
    assert response.status_code == 422 and password_hash not in response.text
    assert session.scalar(select(func.count()).select_from(User)) == 1

    with pytest.raises(IntegrityError), session.begin_nested():
        session.add(User(email=EMPLOYEE_EMAIL, password_hash=password_hash, role="super_admin"))
        session.flush()


@pytest.mark.parametrize("password_hash", ["x" * 256, "secret\x00hash", "", "  "], ids=["too-long", "nul", "empty", "blank"])
def test_unstorable_password_hash_is_rejected_without_echo(client, owner, password_hash):
    body = {"email": EMPLOYEE_EMAIL, "role": "user", "password_hash": password_hash}
    response = client.post(USERS, json=body, headers=owner)
    assert response.status_code == 422
    assert all("input" not in error for error in response.json()["detail"])
    owner_id = client.get(ME, headers=owner).json()["id"]
    response = client.patch(f"{USERS}/{owner_id}/password", json={"password_hash": password_hash}, headers=owner)
    assert response.status_code == 422
    assert all("input" not in error for error in response.json()["detail"])
    assert client.get(ME, headers=owner).status_code == 200


def test_super_admin_can_change_own_password_and_revokes_all_sessions(client, owner):
    other_session = auth_headers(client, OWNER_EMAIL, OWNER_PASSWORD, role="super_admin")
    owner_id = client.get(ME, headers=owner).json()["id"]
    password = "another owner test passphrase"
    body = {"password_hash": password_hasher.hash(password)}
    response = client.patch(f"{USERS}/{owner_id}/password", json=body, headers=owner)
    assert response.status_code == 204
    for headers in (owner, other_session):
        assert client.get(USERS, headers=headers).status_code == 401
    headers = auth_headers(client, OWNER_EMAIL, password, role="super_admin")
    assert client.get(USERS, headers=headers).status_code == 200


def test_user_management_stores_hashes_before_format_is_agreed(
    client: TestClient, session: Session, owner: dict[str, str]
) -> None:
    body = {"email": EMPLOYEE_EMAIL, "password_hash": "frontend-hash", "role": "user"}
    created = client.post(USERS, json=body, headers=owner)
    assert created.status_code == 201
    user_id = created.json()["id"]
    assert session.get(User, user_id).password_hash == "frontend-hash"

    replacement = "another-frontend-hash"
    updated = client.patch(f"{USERS}/{user_id}/password", json={"password_hash": replacement}, headers=owner)
    assert updated.status_code == 204
    assert session.get(User, user_id).password_hash == replacement
    assert login(client, EMPLOYEE_EMAIL, EMPLOYEE_PASSWORD).status_code == 401


@pytest.mark.parametrize(
    "password", ["x" * (MIN_PASSWORD_LENGTH - 1), "x" * (MAX_PASSWORD_LENGTH + 1)], ids=["too-short", "too-long"]
)
def test_bootstrap_rejects_an_invalid_password(
    password: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["manage_users", "bootstrap", OWNER_EMAIL])
    monkeypatch.setattr(manage_users, "getpass", Mock(return_value=password))

    with pytest.raises(SystemExit) as error:
        manage_users.main()

    assert error.value.code == 2
    stderr = capsys.readouterr().err
    assert f"Пароль должен содержать от {MIN_PASSWORD_LENGTH} до {MAX_PASSWORD_LENGTH} символов" in stderr
    assert password not in stderr


def test_bootstrap_only_promotes_first_existing_account(session: Session) -> None:
    first = User(email=OWNER_EMAIL, password_hash="old-hash", is_active=False)
    second = User(email=EMPLOYEE_EMAIL, password_hash="old-hash")
    session.add_all([first, second])
    session.flush()
    session.add(AuthSession(user_id=first.id, token_hash="old-token", expires_at=datetime.now(UTC) + timedelta(hours=1)))
    assert manage_users.bootstrap_super_admin(session, EMPLOYEE_EMAIL, OWNER_PASSWORD)
    assert first.role == second.role == "user"
    assert manage_users.bootstrap_super_admin(session, OWNER_EMAIL, OWNER_PASSWORD) is None
    assert first.role == "super_admin" and first.is_active
    assert password_hasher.verify(OWNER_PASSWORD, first.password_hash)
    assert session.scalar(select(AuthSession).where(AuthSession.user_id == first.id)) is None
    assert manage_users.bootstrap_super_admin(session, OWNER_EMAIL, EMPLOYEE_PASSWORD)
    assert password_hasher.verify(OWNER_PASSWORD, first.password_hash)
