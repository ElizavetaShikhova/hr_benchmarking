from unittest.mock import Mock

import pytest

from backend.models import Conversation, Enterprise
from backend.repositories.hr_repository import HRRepository
from backend.services import chat_service
from backend.services.question_planner import Plan
from backend.services.yandex_client import ModelResponse, YandexClient


@pytest.mark.parametrize(
    ("operation", "right", "value", "status"), [("subtract", 5, -3, "completed"), ("divide", 0, None, "partial")]
)
def test_arithmetic_uses_operands_in_plan_order(operation, right, value, status) -> None:
    repository = Mock(spec=HRRepository)
    repository.count_hires.side_effect = [2, right]
    hires = {"operation": "metric", "metric_code": "hires", "date_from": "2026-09-01", "date_to": "2026-09-30"}
    steps = [hires | {"enterprise_id": i} for i in (2, 1)]
    plan = Plan.model_validate({"steps": steps, "arithmetic": operation})
    saved, data = chat_service.execute_plan(repository, plan)

    assert [call.args[0] for call in repository.count_hires.call_args_list] == [2, 1]
    assert saved == {"steps": steps, operation: [1, 2]}
    assert data["status"] == status
    if operation == "divide":
        assert data["ratio"] == {"value": value, "reason": "division_by_zero"}
    else:
        assert data["difference"] == {"value": value}


@pytest.mark.parametrize(
    ("enterprises", "question", "clarification"),
    [
        ({1: "Север"}, "Как изменилась средняя зарплата на Севере за сентябрь?", "С каким периодом сравнить зарплату?"),
        ({}, "Сравни предприятия", "Справочник предприятий пуст, пока сравнить их не получится."),
    ],
)
def test_model_can_reply_without_calculating(enterprises, question, clarification) -> None:
    client = Mock(spec=YandexClient)
    client.respond.return_value = ModelResponse.model_validate(
        {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": clarification}]}]}
    )
    repository = Mock(spec=HRRepository)
    repository.get_enterprises.return_value = [Enterprise(id=i, name=name) for i, name in enterprises.items()]
    conversation = Conversation(yandex_conversation_id="conv-test")
    reply = chat_service.answer_question(repository, client, conversation, question)
    client.respond.assert_called_once()
    assert client.respond.call_args.args[:2] == ("conv-test", question)
    assert reply.content == clarification
    assert reply.result_data["status"] == "clarification_needed"
    assert reply.analysis_plan is None
    client.create_conversation.assert_not_called()
    assert len(repository.mock_calls) == 1
