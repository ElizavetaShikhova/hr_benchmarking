from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from random import Random

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.constants.metrics import TURNOVER_METRIC_CODE
from backend.database import SessionFactory
from backend.models import Absence, Department, Dismissal, Employee, EmploymentHistory, Enterprise, HRMetricPlan, Position
from temporary_demo_data.seed import employment, load_demo, salary

OBSERVATION_START = date(2025, 1, 1)
OBSERVATION_END = date(2026, 11, 30)
SALARY_REVIEW = date(2026, 4, 1)
DAY = timedelta(days=1)


@dataclass(frozen=True)
class DepartmentProfile:
    name: str
    job: str
    senior_job: str
    salary: int


@dataclass(frozen=True)
class OrganizationProfile:
    name: str
    industry: str
    region: str
    employee_count: int
    exit_probability: float
    monthly_turnover_target: Decimal
    departments: tuple[DepartmentProfile, ...]


ORGANIZATIONS = (
    OrganizationProfile(
        "Уральский модуль",
        "Машиностроение",
        "Свердловская область",
        176,
        0.19,
        Decimal("1.8"),
        (
            DepartmentProfile("Производство", "Оператор станка", "Мастер смены", 83000),
            DepartmentProfile("Инженерная служба", "Инженер-технолог", "Ведущий инженер", 108000),
            DepartmentProfile("Контроль качества", "Контролёр ОТК", "Инженер по качеству", 72000),
        ),
    ),
    OrganizationProfile(
        "Пиксельный контур",
        "Разработка ПО",
        "Республика Татарстан",
        83,
        0.16,
        Decimal("1.5"),
        (
            DepartmentProfile("Разработка", "Разработчик", "Ведущий разработчик", 155000),
            DepartmentProfile("Тестирование", "Инженер по тестированию", "Руководитель тестирования", 108000),
            DepartmentProfile("Поддержка", "Специалист поддержки", "Руководитель поддержки", 73000),
        ),
    ),
    OrganizationProfile(
        "Волжская магистраль",
        "Логистика",
        "Самарская область",
        132,
        0.28,
        Decimal("2.4"),
        (
            DepartmentProfile("Автопарк", "Водитель", "Старший водитель", 85000),
            DepartmentProfile("Склад", "Комплектовщик", "Начальник смены", 65000),
            DepartmentProfile("Диспетчерская", "Диспетчер", "Руководитель группы", 70000),
        ),
    ),
    OrganizationProfile(
        "Маяк Маркет",
        "Розничная торговля",
        "Пермский край",
        184,
        0.38,
        Decimal("3.0"),
        (
            DepartmentProfile("Торговый зал", "Продавец-кассир", "Администратор магазина", 53000),
            DepartmentProfile("Товарный учёт", "Товаровед", "Руководитель товарного учёта", 68000),
            DepartmentProfile("Закупки", "Специалист по закупкам", "Категорийный менеджер", 87000),
        ),
    ),
    OrganizationProfile(
        "Клиника Речной квартал",
        "Медицина",
        "Тюменская область",
        97,
        0.14,
        Decimal("1.1"),
        (
            DepartmentProfile("Амбулатория", "Врач-терапевт", "Заведующий отделением", 112000),
            DepartmentProfile("Диагностика", "Лаборант", "Врач лабораторной диагностики", 69000),
            DepartmentProfile("Регистратура", "Администратор", "Старший администратор", 52000),
        ),
    ),
    OrganizationProfile(
        "Полевая линия",
        "Сельское хозяйство",
        "Алтайский край",
        73,
        0.26,
        Decimal("2.2"),
        (
            DepartmentProfile("Растениеводство", "Механизатор", "Бригадир", 69000),
            DepartmentProfile("Агрономическая служба", "Агроном", "Главный агроном", 84000),
            DepartmentProfile("Ремонтная служба", "Слесарь", "Мастер по ремонту", 62000),
        ),
    ),
    OrganizationProfile(
        "Проектный центр Формат",
        "Проектирование",
        "Челябинская область",
        52,
        0.10,
        Decimal("1.0"),
        (
            DepartmentProfile("Проектирование", "Инженер-проектировщик", "Главный инженер проекта", 99000),
            DepartmentProfile("Сметы", "Сметчик", "Ведущий сметчик", 82000),
            DepartmentProfile("Обследование", "Инженер-обследователь", "Руководитель группы", 92000),
        ),
    ),
    OrganizationProfile(
        "Бюро Чистый баланс",
        "Бухгалтерские услуги",
        "Новосибирская область",
        68,
        0.17,
        Decimal("1.4"),
        (
            DepartmentProfile("Бухгалтерия", "Бухгалтер", "Ведущий бухгалтер", 81000),
            DepartmentProfile("Расчёт зарплаты", "Бухгалтер-расчётчик", "Руководитель группы", 84000),
            DepartmentProfile("Аудит", "Ассистент аудитора", "Аудитор", 93000),
        ),
    ),
)


def _random_date(rng: Random, start: date, end: date) -> date:
    return start + timedelta(days=rng.randint(0, (end - start).days))


def _random_job(
    employee: Employee, profile: OrganizationProfile, roles: list[tuple[Position, Position]], rng: Random
) -> tuple[EmploymentHistory, int]:
    team = rng.choices((0, 1, 2), weights=(60, 30, 10))[0]
    senior = int(rng.random() < 0.18)
    part_time = rng.random() < 0.09
    if rng.random() < 0.35:
        hired = _random_date(rng, OBSERVATION_START, OBSERVATION_END)
    else:
        hired = _random_date(rng, date(2018, 1, 1), OBSERVATION_START - DAY)
    if employee.birth_date is not None:
        hired = max(hired, employee.birth_date + timedelta(days=19 * 366))
    earliest_exit = max(OBSERVATION_START, hired + timedelta(days=45))
    leaving = earliest_exit <= OBSERVATION_END and rng.random() < profile.exit_probability
    end = _random_date(rng, earliest_exit, OBSERVATION_END) if leaving else None
    job = employment(employee, roles[team][senior], hired, end, "part_time" if part_time else "full_time")
    multiplier = (1.33 if senior else 1) * (0.55 if part_time else 1)
    amount = int(round(profile.departments[team].salary * multiplier * rng.uniform(0.87, 1.15), -3))
    return job, amount


def _add_history(session: Session, job: EmploymentHistory, amount: int, rng: Random) -> None:
    if job.end_date is not None:
        voluntary = rng.random() < 0.78
        reason = "По собственному желанию" if voluntary else rng.choice(("Сокращение штата", "Истечение договора"))
        session.add(Dismissal(employment_id=job.id, dismissal_date=job.end_date, reason=reason, voluntary=voluntary))

    observed_end = job.end_date or OBSERVATION_END
    if job.start_date < SALARY_REVIEW <= observed_end and rng.random() < 0.58:
        new_amount = int(round(amount * rng.uniform(1.04, 1.14), -3))
        session.add_all([salary(job, amount, end=SALARY_REVIEW - DAY), salary(job, new_amount, SALARY_REVIEW)])
    else:
        session.add(salary(job, amount))

    first_day = max(job.start_date, OBSERVATION_START)
    for _ in range(rng.choices((0, 1, 2, 3), weights=(13, 31, 36, 20))[0]):
        start = _random_date(rng, first_day, observed_end)
        kind = rng.choices(("vacation", "sick_leave", "unpaid_leave"), weights=(60, 33, 7))[0]
        length = rng.choice((7, 14)) if kind == "vacation" else rng.randint(1, 8)
        session.add(
            Absence(
                employee_id=job.employee_id,
                start_date=start,
                end_date=min(start + timedelta(days=length - 1), observed_end),
                absence_type=kind,
            )
        )


def _add_workforce(session: Session, profile: OrganizationProfile, roles: list[tuple[Position, Position]], rng: Random) -> None:
    people = []
    for _ in range(profile.employee_count):
        birth_date = _random_date(rng, date(1964, 1, 1), date(2000, 12, 31)) if rng.random() >= 0.025 else None
        gender = rng.choice(("female", "male")) if rng.random() >= 0.015 else None
        people.append(Employee(birth_date=birth_date, gender=gender))
    session.add_all(people)
    session.flush()

    jobs = [_random_job(employee, profile, roles, rng) for employee in people]
    session.add_all([job for job, _ in jobs])
    session.flush()

    for job, amount in jobs:
        _add_history(session, job, amount, rng)


def _add_boundary_cases(session: Session, enterprise: Enterprise, source_role: Position) -> None:
    pilot = Department(enterprise_id=enterprise.id, name="Опытный участок")
    session.add_all([pilot, Department(enterprise_id=enterprise.id, name="Проектный офис")])
    session.flush()
    main_role = Position(department_id=pilot.id, title="Инженер-наладчик")
    part_role = Position(department_id=pilot.id, title="Техник опытного участка")
    transfer = Employee(birth_date=date(1989, 11, 14), gender="female")
    rehire = Employee(birth_date=None, gender="male")
    parallel = Employee(birth_date=date(1995, 6, 3), gender=None)
    temporary = Employee(birth_date=date(2001, 5, 18), gender="male")
    session.add_all([main_role, part_role, transfer, rehire, parallel, temporary])
    session.flush()

    january = date(2025, 1, 15)
    august_end, september_start = date(2026, 8, 31), date(2026, 9, 1)
    midmonth, september_end = date(2026, 9, 16), date(2026, 9, 30)
    before_transfer = employment(transfer, source_role, january, midmonth - DAY)
    after_transfer = employment(transfer, main_role, midmonth)
    old_job = employment(rehire, main_role, january, august_end)
    new_job = employment(rehire, main_role, midmonth)
    main_job = employment(parallel, main_role, january)
    part_job = employment(parallel, part_role, date(2026, 9, 10), date(2026, 9, 20), "part_time")
    one_day = employment(temporary, part_role, september_end, september_end, "fixed_term")
    session.add_all([before_transfer, after_transfer, old_job, new_job, main_job, part_job, one_day])
    session.flush()
    session.add_all(
        [
            salary(before_transfer, 89000),
            salary(after_transfer, 104000),
            salary(old_job, 92000),
            salary(new_job, 97000),
            salary(main_job, 98000),
            salary(part_job, 31000, start=midmonth),
            salary(one_day, 60000),
            Dismissal(employment_id=old_job.id, dismissal_date=august_end, reason="По собственному желанию", voluntary=True),
            Dismissal(employment_id=one_day.id, dismissal_date=september_end, reason="Истечение договора", voluntary=False),
            Absence(employee_id=parallel.id, start_date=august_end, end_date=date(2026, 9, 8), absence_type="vacation"),
            Absence(
                employee_id=parallel.id, start_date=date(2026, 9, 7), end_date=date(2026, 9, 11), absence_type="sick_leave"
            ),
            Absence(
                employee_id=parallel.id, start_date=date(2026, 9, 19), end_date=date(2026, 9, 20), absence_type="sick_leave"
            ),
            HRMetricPlan(
                enterprise_id=enterprise.id,
                department_id=pilot.id,
                metric_code=TURNOVER_METRIC_CODE,
                period=september_start,
                target_value=Decimal("2.0"),
            ),
        ]
    )


def load_expanded_demo(session: Session) -> int:
    load_demo(session)
    existing_names = set(session.scalars(select(Enterprise.name)))
    added = 0
    for index, profile in enumerate(ORGANIZATIONS):
        if profile.name in existing_names:
            continue
        enterprise = Enterprise(name=profile.name, industry=profile.industry, region=profile.region)
        session.add(enterprise)
        session.flush()

        departments = [Department(enterprise_id=enterprise.id, name=team.name) for team in profile.departments]
        session.add_all(departments)
        session.flush()
        roles = [
            (
                Position(department_id=department.id, title=team.job),
                Position(department_id=department.id, title=team.senior_job),
            )
            for department, team in zip(departments, profile.departments, strict=True)
        ]
        session.add_all([role for pair in roles for role in pair])
        session.flush()

        _add_workforce(session, profile, roles, Random(20261130 + index))
        session.add_all(
            [
                HRMetricPlan(
                    enterprise_id=enterprise.id,
                    metric_code=TURNOVER_METRIC_CODE,
                    period=date(2026, month, 1),
                    target_value=profile.monthly_turnover_target,
                )
                for month in range(1, 11)
            ]
        )
        if index == 0:
            _add_boundary_cases(session, enterprise, roles[0][0])
        added += 1
    return added


def main() -> None:
    with SessionFactory.begin() as session:
        added = load_expanded_demo(session)
    print(f"Организаций добавлено в расширенный набор: {added}.")


if __name__ == "__main__":
    main()
