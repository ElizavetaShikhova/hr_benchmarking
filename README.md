# HR Benchmarking

FastAPI и PostgreSQL для расчёта текучести кадров и хранения личной истории диалогов.

## Запуск

Проект использует Python 3.12 и PostgreSQL 16. Установите [uv](https://docs.astral.sh/uv/getting-started/installation/) и запускайте команды из корня проекта. Версии зависимостей берутся из `uv.lock`.

```bash
uv sync --locked
docker compose up -d --wait db
uv run --locked alembic upgrade head
uv run --locked uvicorn backend.main:app --reload
```

Откройте [интерфейс API](http://127.0.0.1:8000/docs). Если PostgreSQL уже запущен, пропустите команду Docker Compose. По умолчанию используется `postgresql+psycopg://hr:hr@localhost:5432/hr_benchmarking`.

Для другого подключения задайте `DATABASE_URL` в окружении или в файле `.env` в корне проекта. Переменная окружения имеет приоритет. API, команды управления пользователями и миграции используют эту настройку.

Для ручной проверки можно загрузить [временные демоданные](temporary_demo_data/README.md). Каталог с генератором удаляется после перехода на импорт CSV.

## Доступ пользователей

Доступ получают активные аккаунты из таблицы `users`. Домен email может быть любым. Аккаунты добавляются из терминала.

```bash
uv run --locked python -m backend.manage_users add name@example.com
uv run --locked python -m backend.manage_users disable name@example.com
uv run --locked python -m backend.manage_users enable name@example.com
```

Команда `add` запрашивает пароль от 15 до 128 символов. В PostgreSQL сохраняются хеши паролей Argon2id и хеши токенов сессий. Отключение аккаунта завершает его сессии и сохраняет диалоги.

## API

Все пути в таблице начинаются с `/api/v1`. Для запросов после входа передайте `Authorization: Bearer <access_token>`. Сессия действует 24 часа.

| Метод и путь | Назначение |
|---|---|
| `POST /auth/login` | Принимает `email` и `password`, возвращает токен сессии. |
| `GET /auth/me` | Возвращает профиль текущего пользователя. |
| `POST /auth/logout` | Завершает текущую сессию. |
| `POST /conversations` | Создаёт диалог текущего пользователя. |
| `GET /conversations` | Возвращает личные диалоги от недавно обновлённых к старым. |
| `GET /conversations/{conversation_id}` | Возвращает личный диалог и его сообщения по порядку. |
| `POST /conversations/{conversation_id}/messages` | Сохраняет `{"question": "Вопрос"}` в личной истории и возвращает сообщение с кодом `202`. |
| `GET /enterprises` | Возвращает предприятия. |
| `GET /enterprises/{enterprise_id}/departments` | Возвращает подразделения предприятия. |
| `GET /metrics` | Возвращает каталог HR-показателей. |
| `GET /metrics/{metric_code}` | Рассчитывает показатель из каталога за выбранные даты. |
| `POST /statistics/{operation}` | Запускает выбранный статистический метод для заданного признака. |

Неверные данные входа и истёкшая сессия дают `401`. Для чужого диалога API возвращает `404`. Схемы запросов и ответов доступны в `/openapi.json`.

### Расчёт показателей из каталога

Передайте `enterprise_id` и конечную дату `date_to`. Даты задаются в формате `YYYY-MM-DD`. `date_from` по умолчанию совпадает с `date_to`. Обе даты включаются в период. `department_id` ограничивает расчёт выбранным подразделением. При нехватке данных API возвращает `status: insufficient_data` и `value: null`.

```http
GET /api/v1/metrics/average_salary?enterprise_id=1&date_from=2026-09-01&date_to=2026-09-30
```

| Код | Как считается |
| --- | --- |
| `headcount` | Число уникальных сотрудников на `date_to`. |
| `average_headcount` | Средняя дневная численность за период по календарным дням. Дата окончания трудоустройства включается в расчёт. |
| `hires` | Число наймов за период. Внутренние переводы исключаются. |
| `dismissals` | Число увольнений за период. |
| `voluntary_dismissal_share` | Процент увольнений по собственному желанию среди всех увольнений за период. |
| `average_salary` | Средний оклад по дням трудоустройства каждого сотрудника. Оклады параллельных трудоустройств суммируются. Для каждой записи трудоустройства берётся последний действующий оклад на соответствующую дату. |
| `salary_change` | Разница средних окладов в рублях. Из среднего за основной период вычитается среднее за период `comparison_date_from` — `comparison_date_to`. |
| `average_tenure` | Средний непрерывный стаж на предприятии у сотрудников, работающих на `date_to`. Результат в годах, один год равен 365,25 дня. |
| `absence_rate` | Доля дней отсутствия среди рабочих дней трудоустройства. Рабочая неделя — с понедельника по пятницу. Пересекающиеся записи отсутствия считаются один раз за день. |
| `turnover_rate` | Число увольнений, делённое на среднюю дневную численность за период и умноженное на 100%. |

### Статистика по предприятиям

В бэкенде доступны отдельные функции `calculate_mean`, `calculate_median`, `calculate_min`, `calculate_max`, `calculate_sum` и `calculate_count`. Каждая принимает `StatisticsParameters` с кодом признака, предприятиями и датами. Любую функцию можно вызвать из будущего обработчика чата.

В HTTP API операция задаётся в пути, например `POST /api/v1/statistics/mean`. В теле запроса передайте код признака, даты и `enterprise_ids`. Последнее поле принимает один ID, список ID или `"all"`. Даты задаются так же, как у показателей из каталога.

```json
{
  "metric_code": "salary",
  "enterprise_ids": "all",
  "date_from": "2026-09-01",
  "date_to": "2026-09-30"
}
```

- Код `salary` даёт по одному окладу на сотрудника, предприятие и день занятости. Среднее по этой выборке учитывает размеры штатов и длительность занятости.
- Код из `GET /metrics` по умолчанию даёт по одному значению на предприятие. Например, `mean` для `average_salary` усреднит средние зарплаты предприятий с одинаковым весом.
- При `source: "plan"` берётся по одному плану на предприятие за каждый календарный месяц, которого касается период. Для медианы плановой текучести вызовите `POST /api/v1/statistics/median` с `metric_code: "turnover_rate"`.

В ответе `observation_unit` показывает, что считалось одним наблюдением. `sample_size` показывает число использованных значений, а `missing_count` — число пропусков. Операция `count` возвращает размер выборки. Остальные операции на пустой выборке возвращают `insufficient_data` и `null`.

## База данных

Миграции создают HR-таблицы, аккаунты, сессии и личную историю. Планы и результаты анализа возвращаются как JSON. Для исторических диалогов без установленного владельца миграция оставляет `user_id` пустым.

```mermaid
erDiagram
    enterprises ||--o{ departments : contains
    departments ||--o{ positions : contains
    employees ||--o{ employment_history : has
    positions ||--o{ employment_history : assigned
    employment_history ||--o| dismissals : ends
    employment_history ||--o{ salary_history : has
    employees ||--o{ absences : has
    enterprises ||--o{ hr_metric_plans : owns
    departments o|--o{ hr_metric_plans : scopes
    users ||--o{ auth_sessions : has
    users o|--o{ conversations : owns
    conversations ||--o{ messages : contains
```

Модели и ограничения описаны в `backend/models.py`. Миграция `0001` создаёт исходную схему, `0002` добавляет аккаунты, сессии и связь диалога с владельцем, `0003` разрешает пропуски даты рождения и пола сотрудника, `0004` удаляет поле `is_saved` из сообщений.

## Проверка

Для тестов укажите в `DATABASE_URL` отдельную пустую базу PostgreSQL 16. GitHub Actions выполняет эти проверки на каждом pull request.

```bash
uv sync --locked
uv run --locked ruff check
uv run --locked alembic upgrade head
uv run --locked pytest temporary_demo_data/test_seed.py
uv run --locked python -m temporary_demo_data.seed
uv run --locked pytest
uv run --locked alembic check
```

## Следующие этапы

- Добавить загрузку CSV заказчиком и импорт кадровых данных в PostgreSQL.
- Добавить сравнение предприятий, подразделений, периодов и планов.
- Подключить анализ вопросов. LLM предлагает параметры расчёта, а бэкенд проверяет их и считает показатели. Внешняя LLM получает разрешённые агрегаты по группам достаточного размера.
- Реализовать просмотр таблиц и экспорт разрешённых данных в CSV и XLSX.
