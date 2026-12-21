import re
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models import AuthSession, User, password_hasher


class TestAuth:
    password = "test account passphrase"

    def add_user(self, session: Session, email: str) -> User:
        user = User(email=email, password_hash=password_hasher.hash(self.password))
        session.add(user)
        session.flush()
        return user

    def login(self, client: TestClient, email: str) -> dict[str, str]:
        response = client.post("/api/v1/auth/login", json={"email": email, "password": self.password})
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        token = response.json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    def test_only_active_accounts_can_log_in_and_use_sessions(self, client: TestClient, session: Session) -> None:
        email = "owner@example.com"
        credentials = {"email": email, "password": self.password}
        for path in ["/api/v1/conversations", "/api/v1/metrics", "/api/v1/auth/me"]:
            response = client.get(path)
            assert response.status_code == 401
            assert response.headers["WWW-Authenticate"] == "Bearer"
        assert client.post("/api/v1/auth/register", json=credentials).status_code == 404
        assert client.post("/api/v1/auth/login", json=credentials).status_code == 401

        user = self.add_user(session, email)
        assert user.password_hash.startswith("$argon2id$")
        wrong_credentials = credentials | {"password": "incorrect test password"}
        assert client.post("/api/v1/auth/login", json=wrong_credentials).status_code == 401
        headers = self.login(client, "OWNER@EXAMPLE.COM")
        token = headers["Authorization"].split()[1]
        stored_hash = session.scalar(select(AuthSession.token_hash).where(AuthSession.user_id == user.id))
        assert re.search(r"^[0-9a-f]{64}$", stored_hash)
        assert stored_hash != token
        profile = client.get("/api/v1/auth/me", headers=headers).json()
        assert set(profile) == {"id", "email", "created_at", "role"}
        assert profile["email"] == email and profile["role"] == "user"

        user.is_active = False
        session.flush()
        assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
        assert client.post("/api/v1/auth/login", json=credentials).status_code == 401

    def test_conversation_history_is_private_and_persists_across_sessions(self, client: TestClient, session: Session) -> None:
        owner_email = "owner@example.com"
        other_email = "other@example.org"
        self.add_user(session, owner_email)
        self.add_user(session, other_email)
        owner = self.login(client, owner_email)
        other = self.login(client, other_email)

        response = client.post("/api/v1/conversations", headers=owner)
        assert response.status_code == 201
        path = f"/api/v1/conversations/{response.json()['id']}"
        question = {"question": "Мой вопрос"}
        response = client.post(f"{path}/messages", json=question, headers=owner)
        assert response.status_code == 202
        message = response.json()

        assert client.get("/api/v1/conversations", headers=other).json() == []
        assert client.get(path, headers=other).status_code == 404
        assert client.post(f"{path}/messages", json=question, headers=other).status_code == 404

        assert client.post("/api/v1/auth/logout", headers=owner).status_code == 204
        assert client.get(path, headers=owner).status_code == 401
        new_session = self.login(client, owner_email)
        assert client.get(path, headers=new_session).json()["messages"] == [message]

    def test_expired_sessions_and_validation_errors(self, client: TestClient, session: Session) -> None:
        email = "owner@example.com"
        user = self.add_user(session, email)
        headers = self.login(client, email)
        auth_session = session.scalars(select(AuthSession).where(AuthSession.user_id == user.id)).one()
        auth_session.expires_at = datetime.now(UTC) - timedelta(hours=1)
        session.flush()
        assert client.get("/api/v1/auth/me", headers=headers).status_code == 401

        path = "/api/v1/auth/login"
        missing_email = client.post(path, json={"password": self.password})
        malformed_json = client.post(
            path, content=f'{{"password": "{self.password}",', headers={"Content-Type": "application/json"}
        )
        for response in (missing_email, malformed_json):
            assert response.status_code == 422
            assert self.password not in response.text
