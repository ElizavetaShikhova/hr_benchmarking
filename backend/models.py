from datetime import date, datetime
from decimal import Decimal
from typing import Literal

import sqlalchemy as sa
from pwdlib import PasswordHash
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from backend.constants.app import DEFAULT_CONVERSATION_TITLE

password_hasher = PasswordHash.recommended()
UserRole = Literal["super_admin", "admin", "user"]


class Base(DeclarativeBase):
    pass


class Enterprise(Base):
    __tablename__ = "enterprises"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    industry: Mapped[str]
    region: Mapped[str]


class Department(Base):
    __tablename__ = "departments"
    __table_args__ = (sa.UniqueConstraint("id", "enterprise_id", name="uq_departments_enterprise"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    enterprise_id: Mapped[int] = mapped_column(sa.ForeignKey("enterprises.id"))
    name: Mapped[str]


class Position(Base):
    __tablename__ = "positions"
    id: Mapped[int] = mapped_column(primary_key=True)
    department_id: Mapped[int] = mapped_column(sa.ForeignKey("departments.id"))
    title: Mapped[str]


class Employee(Base):
    __tablename__ = "employees"
    id: Mapped[int] = mapped_column(primary_key=True)
    birth_date: Mapped[date | None]
    gender: Mapped[str | None]


class EmploymentHistory(Base):
    __tablename__ = "employment_history"
    __table_args__ = (sa.CheckConstraint("end_date IS NULL OR end_date >= start_date", name="ck_employment_dates"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(sa.ForeignKey("employees.id"))
    position_id: Mapped[int] = mapped_column(sa.ForeignKey("positions.id"))
    start_date: Mapped[date]
    end_date: Mapped[date | None]
    employment_type: Mapped[str]


class Dismissal(Base):
    __tablename__ = "dismissals"
    id: Mapped[int] = mapped_column(primary_key=True)
    employment_id: Mapped[int] = mapped_column(sa.ForeignKey("employment_history.id"), unique=True)
    dismissal_date: Mapped[date]
    reason: Mapped[str]
    voluntary: Mapped[bool]


class SalaryHistory(Base):
    __tablename__ = "salary_history"
    __table_args__ = (
        sa.Index("ix_salary_history_employment_effective_from_id", "employment_id", "effective_from", "id"),
        sa.CheckConstraint("effective_to IS NULL OR effective_to >= effective_from", name="ck_salary_dates"),
        sa.CheckConstraint("salary >= 0", name="ck_salary_nonnegative"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    employment_id: Mapped[int] = mapped_column(sa.ForeignKey("employment_history.id"))
    effective_from: Mapped[date]
    effective_to: Mapped[date | None]
    salary: Mapped[Decimal] = mapped_column(sa.Numeric(14, 2))


class Absence(Base):
    __tablename__ = "absences"
    __table_args__ = (sa.CheckConstraint("end_date >= start_date", name="ck_absence_dates"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(sa.ForeignKey("employees.id"))
    start_date: Mapped[date]
    end_date: Mapped[date]
    absence_type: Mapped[str]


class HRMetricPlan(Base):
    __tablename__ = "hr_metric_plans"
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["department_id", "enterprise_id"],
            ["departments.id", "departments.enterprise_id"],
            name="fk_metric_plan_department",
        ),
        sa.UniqueConstraint(
            "enterprise_id",
            "department_id",
            "metric_code",
            "period",
            name="uq_metric_plan_scope",
            postgresql_nulls_not_distinct=True,
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    enterprise_id: Mapped[int] = mapped_column(sa.ForeignKey("enterprises.id"))
    department_id: Mapped[int | None]
    metric_code: Mapped[str]
    period: Mapped[date]
    target_value: Mapped[Decimal] = mapped_column(sa.Numeric(14, 4))


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        sa.CheckConstraint("role IN ('super_admin', 'admin', 'user')", name="ck_users_role"),
        sa.Index("uq_users_super_admin", "role", unique=True, postgresql_where=sa.text("role = 'super_admin'")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(sa.String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(sa.String(255))
    role: Mapped[UserRole] = mapped_column(sa.String(16), server_default="user")
    is_active: Mapped[bool] = mapped_column(server_default=sa.true())
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    token_hash: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(sa.ForeignKey("users.id", ondelete="CASCADE"), index=True)
    user: Mapped[User] = relationship()
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_message_role"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(sa.ForeignKey("conversations.id"))
    role: Mapped[str]
    content: Mapped[str] = mapped_column(sa.Text)
    analysis_plan: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))
    result_data: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (sa.Index("ix_conversations_user_updated_at_id", "user_id", "updated_at", "id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(sa.ForeignKey("users.id", name="fk_conversations_user_id", ondelete="SET NULL"))
    yandex_conversation_id: Mapped[str | None] = mapped_column(unique=True)
    yandex_catalog_hash: Mapped[str | None] = mapped_column(sa.String(64))
    title: Mapped[str] = mapped_column(server_default=DEFAULT_CONVERSATION_TITLE)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), onupdate=sa.func.now()
    )
    messages: Mapped[list[Message]] = relationship(order_by=(Message.created_at, Message.id), viewonly=True)
