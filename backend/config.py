from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", case_sensitive=True, extra="ignore",
        arbitrary_types_allowed=True, hide_input_in_errors=True,
    )
    database_url: Annotated[URL, NoDecode] = Field(
        default=make_url("postgresql+psycopg://hr:hr@localhost:5432/hr_benchmarking"),
        validation_alias="DATABASE_URL",
        repr=False,
    )

    @field_validator("database_url", mode="before")
    @classmethod
    def parse_database_url(cls, value: str | URL) -> URL:
        try:
            url = make_url(value)
        except (ArgumentError, ValueError):
            raise ValueError("Укажите корректную строку подключения PostgreSQL.") from None
        if url.get_backend_name() != "postgresql":
            raise ValueError("Укажите строку подключения PostgreSQL.")
        return url


settings = Settings()

API_PREFIX = "/api/v1"
AUTH_SESSION_LIFETIME_SECONDS = 24 * 60 * 60
MIN_PASSWORD_LENGTH = 15
MAX_PASSWORD_LENGTH = 128
DEFAULT_CONVERSATION_TITLE = "Новый диалог"
CONVERSATION_NOT_FOUND_MESSAGE = "Диалог не найден."
MESSAGE_NOT_FOUND_MESSAGE = "Сообщение не найдено."
ENTERPRISE_NOT_FOUND_MESSAGE = "Предприятие не найдено."
DEPARTMENT_NOT_FOUND_MESSAGE = "Подразделение не найдено в указанном предприятии."
TURNOVER_PERIOD_MESSAGE = "Укажите первый день месяца."
TURNOVER_METRIC_CODE = "turnover_rate"
TURNOVER_DECIMAL_PLACES = 4
METRICS = (
    {"code": "headcount", "name": "Численность на дату", "unit": "чел."},
    {"code": "average_headcount", "name": "Средняя численность за период", "unit": "чел."},
    {"code": "hires", "name": "Принято сотрудников", "unit": "чел."},
    {"code": "dismissals", "name": "Уволено сотрудников", "unit": "чел."},
    {"code": TURNOVER_METRIC_CODE, "name": "Текучесть кадров", "unit": "%"},
    {"code": "voluntary_dismissal_share", "name": "Доля добровольных увольнений", "unit": "%"},
    {"code": "average_salary", "name": "Средняя зарплата", "unit": "руб."},
    {"code": "salary_change", "name": "Изменение средней зарплаты", "unit": "руб."},
    {"code": "absence_rate", "name": "Уровень отсутствий", "unit": "%"},
    {"code": "average_tenure", "name": "Средний стаж", "unit": "лет"},
)
