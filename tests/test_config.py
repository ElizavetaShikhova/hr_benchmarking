from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.config import Settings


def test_settings_defaults_to_local_postgresql(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    url = Settings(_env_file=None).database_url
    assert (url.drivername, url.host, url.port, url.database) == ("postgresql+psycopg", "localhost", 5432, "hr_benchmarking")


def test_environment_takes_priority_over_dotenv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    (tmp_path / ".env").write_text(
        "DATABASE_URL=postgresql+psycopg://localhost/from_file\nOTHER_SETTING=ignored\n", encoding="utf-8",
    )
    assert Settings().database_url.database == "from_file"

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://hr@/from_env?host=/var/run/postgresql")
    url = Settings().database_url
    assert url.database == "from_env"
    assert url.username == "hr"
    assert url.query["host"] == "/var/run/postgresql"


@pytest.mark.parametrize("value", ["", "not-a-url", "sqlite:///benchmark.db", "postgresql+psycopg://localhost:oops/db"])
def test_settings_rejects_invalid_database_url(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("DATABASE_URL", value)

    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)

    assert error.value.errors(include_input=False)[0]["loc"] == ("DATABASE_URL",)
