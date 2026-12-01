import sys

import pytest

from backend import manage_users
from backend.config import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH


@pytest.mark.parametrize("password", ["x" * (MIN_PASSWORD_LENGTH - 1), "x" * (MAX_PASSWORD_LENGTH + 1)],
                         ids=["too-short", "too-long"])
def test_add_user_rejects_an_invalid_password(
    password: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "argv", ["manage_users", "add", "owner@example.com"])
    monkeypatch.setattr(manage_users, "getpass", lambda _prompt: password)

    with pytest.raises(SystemExit) as error:
        manage_users.main()

    assert error.value.code == 2
    stderr = capsys.readouterr().err
    assert f"Пароль должен содержать от {MIN_PASSWORD_LENGTH} до {MAX_PASSWORD_LENGTH} символов" in stderr
    assert password not in stderr
