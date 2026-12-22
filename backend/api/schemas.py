from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, EmailStr, Field, JsonValue, PositiveInt, SecretStr, field_validator, model_validator

from backend.constants.app import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH
from backend.models import UserRole
from backend.services.statistics_service import StatisticSource, StatisticsParameters, feature_unit

Password = Annotated[SecretStr, Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)]

class Credentials(BaseModel):
    email: EmailStr
    password: Password

class UserProfile(BaseModel, from_attributes=True):
    id: int
    email: str
    role: UserRole
    created_at: datetime

class ManagedUser(UserProfile):
    is_active: bool

class UserPasswordChange(BaseModel, extra="forbid"):
    password_hash: SecretStr = Field(min_length=1, max_length=255, description="Хеш пароля, сформированный фронтендом.")

    @field_validator("password_hash")
    @classmethod
    def validate_password_hash(cls, value: SecretStr) -> SecretStr:
        password_hash = value.get_secret_value()
        if not password_hash.strip() or "\x00" in password_hash:
            raise ValueError("Хеш не должен быть пустым или содержать нулевой символ.")
        return value

class UserRoleChange(BaseModel, extra="forbid"):
    role: Literal["admin", "user"]

class UserPromotion(BaseModel, extra="forbid"):
    email: EmailStr

class UserCreate(UserPasswordChange, UserRoleChange):
    email: EmailStr

class AccessToken(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    role: UserRole

class MessageCreate(BaseModel):
    question: str = Field(min_length=1, pattern=r"\S")

    @field_validator("question")
    @classmethod
    def validate_question(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Вопрос содержит нулевой символ.")
        return value

class Conversation(BaseModel, from_attributes=True):
    id: int
    title: str
    created_at: datetime
    updated_at: datetime

class Message(BaseModel, from_attributes=True):
    id: int
    conversation_id: int
    role: Literal["user", "assistant"]
    content: str
    analysis_plan: dict[str, JsonValue] | None = None
    result_data: dict[str, JsonValue] | None = None
    created_at: datetime

class ConversationDetail(Conversation):
    messages: list[Message]

class ReferenceItem(BaseModel, from_attributes=True):
    id: int
    name: str

class Metric(BaseModel):
    code: str
    name: str
    unit: str

def dates_in_order(start: date | None, end: date | None) -> bool:
    return start is None or end is None or start <= end

class MetricPeriod(BaseModel):
    date_to: date
    date_from: date | None = None
    comparison_date_from: date | None = None
    comparison_date_to: date | None = None

    @model_validator(mode="after")
    def validate_dates(self) -> "MetricPeriod":
        if not dates_in_order(self.date_from, self.date_to):
            raise ValueError("Начало периода должно предшествовать его окончанию или совпадать с ним.")
        start, end = self.comparison_date_from, self.comparison_date_to
        if (start is None) != (end is None):
            raise ValueError("Укажите обе даты периода сравнения.")
        if not dates_in_order(start, end):
            raise ValueError("Неверный порядок дат периода сравнения.")
        return self

    @property
    def period_start(self) -> date:
        return self.date_from or self.date_to

    @property
    def comparison_period(self) -> tuple[date, date] | None:
        if self.comparison_date_from is not None and self.comparison_date_to is not None:
            return self.comparison_date_from, self.comparison_date_to
        return None

class MetricQuery(MetricPeriod):
    enterprise_id: int = Field(gt=0)
    department_id: int | None = Field(default=None, gt=0)

class StatisticsQuery(MetricPeriod, extra="forbid"):
    metric_code: str = Field(description="Код показателя из каталога или salary для окладов по человеко-дням.")
    enterprise_ids: PositiveInt | Annotated[list[PositiveInt], Field(min_length=1)] | Literal["all"] = Field(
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
            self.metric_code, self.enterprise_ids, self.period_start, self.date_to, self.source, self.comparison_period
        )

class ErrorResponse(BaseModel):
    detail: str
