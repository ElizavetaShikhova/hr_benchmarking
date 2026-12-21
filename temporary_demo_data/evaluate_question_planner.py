import json
from contextlib import ExitStack
from datetime import date
from statistics import median
from time import perf_counter

from backend.config import settings
from backend.models import Conversation
from backend.services.question_planner import ChatReply, plan_question, prepare_conversation
from backend.services.yandex_client import YandexClient

ENTERPRISES = {1: "Север", 2: "Юг"}
REFERENCE_DATE = date(2026, 12, 8)
CASES = (
    (
        "Какая была текучесть на Севере в сентябре 2026 года?",
        {
            "operation": "metric",
            "metric_code": "turnover_rate",
            "enterprise_id": 1,
            "date_from": "2026-09-01",
            "date_to": "2026-09-30",
        },
    ),
    (
        "Сколько сотрудников работало на Юге 30 сентября 2026 года?",
        {
            "operation": "metric",
            "metric_code": "headcount",
            "enterprise_id": 2,
            "date_from": "2026-09-30",
            "date_to": "2026-09-30",
        },
    ),
    (
        "Сколько человек уволилось с Севера в третьем квартале 2026 года?",
        {
            "operation": "metric",
            "metric_code": "dismissals",
            "enterprise_id": 1,
            "date_from": "2026-07-01",
            "date_to": "2026-09-30",
        },
    ),
    (
        "Что со средней численностью на Юге в прошлом месяце?",
        {
            "operation": "metric",
            "metric_code": "average_headcount",
            "enterprise_id": 2,
            "date_from": "2026-11-01",
            "date_to": "2026-11-30",
        },
    ),
    (
        "Как изменилась средняя зарплата на Севере в сентябре 2026 года относительно августа 2026 года?",
        {
            "operation": "metric",
            "metric_code": "salary_change",
            "enterprise_id": 1,
            "date_from": "2026-09-01",
            "date_to": "2026-09-30",
            "comparison_date_from": "2026-08-01",
            "comparison_date_to": "2026-08-31",
        },
    ),
    (
        "Найди средний оклад сотрудников по всем предприятиям за август 2026, объединив сотрудников в одну выборку",
        {
            "operation": "mean",
            "metric_code": "salary",
            "enterprise_ids": "all",
            "source": "actual",
            "date_from": "2026-08-01",
            "date_to": "2026-08-31",
        },
    ),
    (
        "Посчитай медиану средних зарплат предприятий Север и Юг за август 2026 года",
        {
            "operation": "median",
            "metric_code": "average_salary",
            "enterprise_ids": [1, 2],
            "source": "actual",
            "date_from": "2026-08-01",
            "date_to": "2026-08-31",
        },
    ),
    (
        "Какая медиана плановой текучести по всем предприятиям за сентябрь и октябрь 2026 года?",
        {
            "operation": "median",
            "metric_code": "turnover_rate",
            "enterprise_ids": "all",
            "source": "plan",
            "date_from": "2026-09-01",
            "date_to": "2026-10-31",
        },
    ),
    ("Какая текучесть на Севере?", None),
    ("Сколько было увольнений в сентябре 2026 года?", None),
    ("Сколько сотрудников работало на Востоке 30 сентября 2026 года?", None),
    ("Какая текучесть в отделе продаж на Севере в сентябре 2026 года?", None),
    ("Сколько стоит кофе?", None),
)


def matches_step(actual, expected) -> bool:
    match actual, expected:
        case {"enterprise_ids": list(ids)}, {"enterprise_ids": scope}:
            actual = actual | {"enterprise_ids": sorted(set(ids))}
            expected = expected | {"enterprise_ids": sorted(ENTERPRISES if scope == "all" else scope)}
    return actual == expected


def delete_conversation(client: YandexClient, conversation_id: str) -> None:
    client.delete(f"conversations/{conversation_id}").raise_for_status()


def main() -> int:
    folder_id = settings.yandex_folder_id
    api_key = settings.yandex_api_key
    if not folder_id or not api_key or not api_key.get_secret_value().strip():
        print("Для проверки задайте YANDEX_FOLDER_ID и YANDEX_API_KEY в локальном .env.")
        return 2

    correct = 0
    elapsed = []
    with YandexClient(folder_id, api_key) as client:
        for question, expected in CASES:
            started_at = perf_counter()
            conversation_id = prepare_conversation(client, Conversation(), ENTERPRISES, REFERENCE_DATE)
            if not conversation_id:
                print("Не удалось создать тестовый диалог.")
                return 2
            with ExitStack() as cleanup:
                cleanup.callback(delete_conversation, client, conversation_id)
                result = plan_question(client, conversation_id, question, enterprises=ENTERPRISES)
            if isinstance(result, ChatReply):
                error = result.result_data.get("error")
                if error:
                    print(f"ОШИБКА | {question} | {error}")
                    if error == "model_unavailable":
                        return 2
                    continue
                actual = None
                print(f"  Ответ без расчёта — {result.content}")
            else:
                steps = [step.model_dump(mode="json", exclude_none=True) for step in result.plan.steps]
                actual = steps[0] if len(steps) == 1 and not result.plan.arithmetic else steps
            elapsed.append(perf_counter() - started_at)
            matched = matches_step(actual, expected)
            correct += matched
            print(f"{'OK' if matched else 'НЕ СОВПАЛО'} | {question}")
            if not matched:
                print("  Ожидалось", json.dumps(expected, ensure_ascii=False))
                print("  Получено", json.dumps(actual, ensure_ascii=False))

    print(f"Совпало с ожидаемым результатом {correct}/{len(CASES)} ({correct / len(CASES):.0%}).")
    if elapsed:
        print(f"Медиана времени для корректно разобранных ответов — {median(elapsed):.2f} с.")
    return 0 if correct == len(CASES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
