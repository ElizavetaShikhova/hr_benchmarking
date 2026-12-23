from contextlib import suppress
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
        arbitrary_types_allowed=True,
        hide_input_in_errors=True,
    )
    database_url: Annotated[URL, NoDecode] = Field(
        default=make_url("postgresql+psycopg://hr:hr@localhost:5432/hr_benchmarking"),
        validation_alias="DATABASE_URL",
        repr=False,
    )
    yandex_folder_id: str | None = Field(default=None, validation_alias="YANDEX_FOLDER_ID")
    yandex_api_key: SecretStr | None = Field(default=None, validation_alias="YANDEX_API_KEY", repr=False)

    @field_validator("database_url", mode="before")
    @classmethod
    def parse_database_url(cls, value: str | URL) -> URL:
        with suppress(ArgumentError, ValueError):
            url = make_url(value)
            if url.get_backend_name() == "postgresql":
                return url
        raise ValueError("Проверьте строку подключения PostgreSQL в DATABASE_URL.")


settings = Settings()
