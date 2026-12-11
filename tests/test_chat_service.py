import json
from unittest.mock import Mock

import pytest
from pydantic import SecretStr

from backend.repositories.hr_repository import HRRepository
from backend.services import chat_service
from backend.services.question_planner import Plan


@pytest.mark.parametrize(("operation", "right", "value", "status"), [
    ("subtract", 5, -3, "completed"), ("divide", 0, None, "partial"),
])
def test_arithmetic_uses_operands_in_plan_order(operation, right, value, status) -> None:
    repository = Mock(spec=HRRepository)
    repository.count_hires.side_effect = [2, right]
    hires = {"operation": "metric", "metric_code": "hires", "date_from": "2026-09-01", "date_to": "2026-09-30"}
    steps = [{**hires, "enterprise_id": i} for i in (2, 1)]
    plan = Plan.model_validate({"steps": steps, "arithmetic": operation})
    saved, data = chat_service.execute_plan(repository, plan)

    assert [call.args[0] for call in repository.count_hires.call_args_list] == [2, 1]
    assert saved == {"steps": steps, operation: [1, 2]}
    assert data["status"] == status
    if operation == "divide":
        assert data["ratio"] == {"value": value, "reason": "division_by_zero"}
    else:
        assert data["difference"] == {"value": value}


@pytest.mark.parametrize(("enterprises", "question", "clarification"), [
    ({1: "Север"}, "Как изменилась средняя зарплата на Севере за сентябрь?", "С каким периодом сравнить зарплату?"),
    ({}, "Сравни предприятия", "Справочник предприятий пуст, пока сравнить их не получится."),
])
def test_model_can_reply_without_calculating(monkeypatch, enterprises, question, clarification) -> None:
    completion = Mock(return_value=json.dumps({"clarification": clarification}, ensure_ascii=False))
    monkeypatch.setattr("backend.services.question_planner.request_completion", completion)
    repository = Mock()
    reply = chat_service.answer_question(
        repository, question,
        folder_id="test", api_key=SecretStr("test"), enterprises=enterprises,
    )
    completion.assert_called_once()
    assert completion.call_args.kwargs["context"]["enterprises"] == enterprises
    assert reply.content == clarification
    assert reply.result_data["status"] == "clarification_needed"
    assert reply.analysis_plan is None
    assert not repository.mock_calls
