from argparse import ArgumentParser
from getpass import getpass

from pydantic import EmailStr, TypeAdapter
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from backend.api.schemas import Password
from backend.constants.app import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH
from backend.database import SessionFactory
from backend.models import AuthSession, User, password_hasher


def bootstrap_super_admin(session: Session, email: str, password: str) -> str | None:
    session.execute(text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))
    first_user = session.scalar(select(User).order_by(User.id).limit(1))
    if first_user is None:
        session.add(User(email=email, password_hash=password_hasher.hash(password), role="super_admin"))
        return None
    if first_user.role == "super_admin":
        return "Главный администратор уже настроен."
    if first_user.email != email:
        return "В существующей базе укажите email первого пользователя."

    first_user.role = "super_admin"
    first_user.password_hash = password_hasher.hash(password)
    first_user.is_active = True
    session.execute(delete(AuthSession).where(AuthSession.user_id == first_user.id))
    return None


def main() -> None:
    parser = ArgumentParser(description="Первичная настройка главного администратора HR Benchmarking")
    parser.add_argument("action", choices=["bootstrap"])
    parser.add_argument("email")
    args = parser.parse_args()

    email_adapter = TypeAdapter(EmailStr)
    if not email_adapter.validator.isinstance_python(args.email):
        parser.error("Укажите корректный email.")
    email = email_adapter.validate_python(args.email).casefold()

    password = getpass("Пароль: ")
    if not TypeAdapter(Password).validator.isinstance_python(password):
        parser.error(f"Пароль должен содержать от {MIN_PASSWORD_LENGTH} до {MAX_PASSWORD_LENGTH} символов.")
    if password != getpass("Повторите пароль: "):
        parser.error("Пароли не совпадают.")
    with SessionFactory.begin() as session:
        error = bootstrap_super_admin(session, email, password)
        if error:
            parser.error(error)
    print(f"Главный администратор {email} настроен.")


if __name__ == "__main__":
    main()
