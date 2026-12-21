from datetime import date, datetime
from typing import Annotated, Literal, Optional, Union

from pydantic import (
    BaseModel, ConfigDict, EmailStr, Field, JsonValue, PositiveInt, SecretStr, field_validator, model_validator,
)

from backend.config import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH
from backend.models import UserRole
from backend.services.statistics_service import StatisticSource, StatisticsParameters, feature_unit


Password = Annotated[SecretStr, Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)]


class Credentials(BaseModel):
    email: EmailStr
    password: Password


class UserProfile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    role: UserRole
    created_at: datetime


class ManagedUser(UserProfile):
    is_active: bool


class UserPasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password_hash: SecretStr = Field(max_length=255, description="Хеш пароля, сформированный фронтендом.")

    @field_validator("password_hash")
    @classmethod
    def reject_null_character(cls, value: SecretStr) -> SecretStr:
        if "\x00" in value.get_secret_value():
            raise ValueError("Строка содержит нулевой символ.")
        return value


class UserRoleChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["admin", "user"]


class UserCreate(UserPasswordChange, UserRoleChange):
    email: EmailStr


class AccessToken(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    role: UserRole


class MessageCreate(BaseModel):
    question: str = Field(min_length=1, pattern=r"\S")


class Conversation(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    created_at: datetime
    updated_at: datetime


class Message(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    conversation_id: int
    role: Literal["user", "assistant"]
    content: str
    analysis_plan: Optional[dict[str, JsonValue]] = None
    result_data: Optional[dict[str, JsonValue]] = None
    created_at: datetime


class ConversationDetail(Conversation):
    messages: list[Message]


class ReferenceItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str


class Metric(BaseModel):
    code: str
    name: str
    unit: str


class MetricPeriod(BaseModel):
    date_to: date
    date_from: Optional[date] = None
    comparison_date_from: Optional[date] = None
    comparison_date_to: Optional[date] = None

    @model_validator(mode="after")
    def validate_dates(self) -> "MetricPeriod":
        if self.date_from is not None and self.date_from > self.date_to:
            raise ValueError("Начало периода должно предшествовать его окончанию или совпадать с ним.")
        if (self.comparison_date_from is None) != (self.comparison_date_to is None):
            raise ValueError("Укажите обе даты периода сравнения.")
        if (self.comparison_date_from is not None and self.comparison_date_to is not None
                and self.comparison_date_from > self.comparison_date_to):
            raise ValueError("Неверный порядок дат периода сравнения.")
        return self

    @property
    def period_start(self) -> date:
        return self.date_from or self.date_to

    @property
    def comparison_period(self) -> Optional[tuple[date, date]]:
        if self.comparison_date_from is not None and self.comparison_date_to is not None:
            return self.comparison_date_from, self.comparison_date_to
        return None


class MetricQuery(MetricPeriod):
    enterprise_id: int = Field(gt=0)
    department_id: Optional[int] = Field(default=None, gt=0)


class StatisticsQuery(MetricPeriod):
    model_config = ConfigDict(extra="forbid")

    metric_code: str = Field(description="Код показателя из каталога или salary для окладов по человеко-дням.")
    enterprise_ids: Union[PositiveInt, Annotated[list[PositiveInt], Field(min_length=1)], Literal["all"]] = Field(
        description="ID предприятия, список ID или all для всех предприятий."
    )
    source: StatisticSource = "actual"

    @model_validator(mode="after")
    def validate_feature(self) -> "StatisticsQuery":
        if feature_unit(self.metric_code, self.source) is None:
            raise ValueError("Неизвестный признак для выбранного источника.")
        return self

    @property
    def parameters(self) -> StatisticsParameters:
        return StatisticsParameters(
            self.metric_code, self.enterprise_ids, self.period_start, self.date_to, self.source, self.comparison_period,
        )


class ErrorResponse(BaseModel):
    detail: str
