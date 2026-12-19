from pathlib import Path
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse

from backend import config
from backend.api.auth import CurrentSession, SessionDep, auth_router, get_current_session
from backend.api.users import users_router
from backend.api.schemas import (
    Conversation,
    ConversationDetail,
    ErrorResponse,
    Message,
    MessageCreate,
    Metric,
    MetricQuery,
    ReferenceItem,
    StatisticsQuery,
)
from backend.models import Conversation as ConversationModel
from backend.repositories.conversation_repository import ConversationRepository
from backend.repositories.hr_repository import HRRepository
from backend.services import statistics_service
from backend.services.chat_service import answer_question
from backend.services.hr_import import HRImportError, HRImportTooLarge, parse_workbook, replace_hr_data
from backend.services.yandex_client import YandexClient
from backend.services.analytics_service import MetricResult, calculate_metric_result

router = APIRouter(prefix=config.API_PREFIX)
protected_router = APIRouter(
    dependencies=[Depends(get_current_session)],
    responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
)
HR_DATA_TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "hr_data_template.xlsx"
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def require_conversation(repository: ConversationRepository, conversation_id: int, *, for_update: bool = False) -> ConversationModel:
    conversation = repository.get(conversation_id, for_update=for_update)
    if conversation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=config.CONVERSATION_NOT_FOUND_MESSAGE)
    return conversation


def require_enterprise(repository: HRRepository, enterprise_id: int) -> None:
    if not repository.enterprise_exists(enterprise_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=config.ENTERPRISE_NOT_FOUND_MESSAGE)


def require_hr_scope(repository: HRRepository, enterprise_id: int, department_id: Optional[int]) -> None:
    require_enterprise(repository, enterprise_id)
    if department_id is not None and not repository.department_exists(enterprise_id, department_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=config.DEPARTMENT_NOT_FOUND_MESSAGE)


@protected_router.post("/conversations", status_code=status.HTTP_201_CREATED)
def create_conversation(session: SessionDep, current_session: CurrentSession) -> Conversation:
    conversation = ConversationRepository(session, current_session.user_id).create()
    response = Conversation.model_validate(conversation)
    session.commit()
    return response


@protected_router.get("/conversations")
def list_conversations(session: SessionDep, current_session: CurrentSession) -> list[Conversation]:
    repository = ConversationRepository(session, current_session.user_id)
    return [Conversation.model_validate(item) for item in repository.list()]


@protected_router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: int, session: SessionDep, current_session: CurrentSession) -> ConversationDetail:
    repository = ConversationRepository(session, current_session.user_id)
    return ConversationDetail.model_validate(require_conversation(repository, conversation_id))


@protected_router.post("/conversations/{conversation_id}/messages", status_code=status.HTTP_202_ACCEPTED)
def send_message(conversation_id: int, body: MessageCreate, session: SessionDep, current_session: CurrentSession) -> Message:
    repository = ConversationRepository(session, current_session.user_id)
    conversation = require_conversation(repository, conversation_id, for_update=True)
    message = repository.insert_message(conversation, body.question)
    question_id = message.id
    folder_id = config.settings.yandex_folder_id
    api_key = config.settings.yandex_api_key
    if folder_id and api_key and api_key.get_secret_value().strip():
        with YandexClient(folder_id, api_key) as client:
            reply = answer_question(HRRepository(session), client, conversation, body.question)
        if reply.content:
            repository.insert_message(
                conversation, reply.content, role="assistant", analysis_plan=reply.analysis_plan,
                result_data={**reply.result_data, "question_id": question_id},
            )
        else:
            message.analysis_plan = reply.analysis_plan
            message.result_data = reply.result_data

    response = Message.model_validate(message)
    session.commit()
    return response


@protected_router.get("/enterprises")
def list_enterprises(session: SessionDep) -> list[ReferenceItem]:
    return [ReferenceItem.model_validate(item) for item in HRRepository(session).get_enterprises()]


@protected_router.get(
    "/data/template",
    tags=["data"],
    summary="Скачать шаблон кадровых данных",
    response_class=FileResponse,
    responses={
        200: {
            "description": "XLSX-шаблон кадровых данных",
            "content": {XLSX_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}}},
        },
    },
)
def download_data_template() -> FileResponse:
    return FileResponse(HR_DATA_TEMPLATE, media_type=XLSX_MEDIA_TYPE, filename=HR_DATA_TEMPLATE.name)


@protected_router.post(
    "/data/import",
    tags=["data"],
    summary="Заменить кадровые данные из XLSX",
    responses={403: {"model": ErrorResponse}, 413: {"model": ErrorResponse}},
)
def import_hr_data(
    file: Annotated[UploadFile, File()], session: SessionDep, current_session: CurrentSession,
) -> dict[str, int]:
    if current_session.user.role not in {"admin", "super_admin"}:
        raise HTTPException(status_code=403, detail="Импорт кадровых данных доступен администраторам.")
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(status_code=422, detail="Загрузите файл с расширением .xlsx.")
    try:
        data = parse_workbook(file.file)
    except HRImportTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except HRImportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    counts = replace_hr_data(session, data)
    session.commit()
    return counts


@protected_router.get("/enterprises/{enterprise_id}/departments")
def list_departments(enterprise_id: int, session: SessionDep) -> list[ReferenceItem]:
    repository = HRRepository(session)
    require_enterprise(repository, enterprise_id)
    return [ReferenceItem.model_validate(item) for item in repository.get_departments(enterprise_id)]


@protected_router.get("/metrics")
def list_metrics() -> list[Metric]:
    return [Metric.model_validate(item) for item in config.METRICS]


@protected_router.get("/metrics/{metric_code}")
def get_metric(metric_code: str, query: Annotated[MetricQuery, Query()], session: SessionDep) -> MetricResult:
    if metric_code not in config.METRICS_BY_CODE:
        raise HTTPException(status_code=404, detail="HR-показатель не найден.")

    repository = HRRepository(session)
    require_hr_scope(repository, query.enterprise_id, query.department_id)
    return calculate_metric_result(repository, metric_code, query.enterprise_id, query.period_start, query.date_to,
                                  department_id=query.department_id, comparison=query.comparison_period)


@protected_router.post("/statistics/{operation}")
def get_statistics(
    operation: statistics_service.StatisticOperation, body: StatisticsQuery, session: SessionDep,
) -> statistics_service.StatisticsResult:
    result = statistics_service.STATISTIC_HANDLERS[operation](HRRepository(session), body.parameters)
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=config.ENTERPRISE_NOT_FOUND_MESSAGE)
    return result


router.include_router(auth_router)
router.include_router(users_router)
router.include_router(protected_router)
