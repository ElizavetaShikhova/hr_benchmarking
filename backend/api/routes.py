from importlib.resources import files
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse

from backend.api.auth import CurrentSession, SessionDep, auth_router, get_current_session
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
from backend.api.users import users_router
from backend.config import settings
from backend.constants.app import (
    API_PREFIX,
    CONVERSATION_NOT_FOUND_MESSAGE,
    DEPARTMENT_NOT_FOUND_MESSAGE,
    ENTERPRISE_NOT_FOUND_MESSAGE,
)
from backend.constants.hr_import import TEMPLATE_CONTENT_TYPE, TEMPLATE_FILENAME
from backend.constants.metrics import METRICS, METRICS_BY_CODE
from backend.models import Conversation as ConversationModel
from backend.repositories.conversation_repository import ConversationRepository
from backend.repositories.hr_repository import HRRepository
from backend.services import statistics_service
from backend.services.analytics_service import MetricResult, calculate_metric_result
from backend.services.chat_service import answer_question
from backend.services.hr_import import parse_workbook, replace_hr_data
from backend.services.yandex_client import YandexClient

router = APIRouter(prefix=API_PREFIX)
protected_router = APIRouter(
    dependencies=[Depends(get_current_session)], responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}}
)


def require_conversation(
    repository: ConversationRepository, conversation_id: int, for_update: bool = False
) -> ConversationModel:
    conversation = repository.get(conversation_id, for_update=for_update)
    if conversation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=CONVERSATION_NOT_FOUND_MESSAGE)
    return conversation


def require_hr_scope(repository: HRRepository, enterprise_id: int, department_id: int | None = None) -> None:
    if not repository.enterprise_exists(enterprise_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ENTERPRISE_NOT_FOUND_MESSAGE)
    if department_id is not None and not repository.department_exists(enterprise_id, department_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=DEPARTMENT_NOT_FOUND_MESSAGE)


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
    message = repository.insert_message(conversation, body.question, role="user")
    folder_id = settings.yandex_folder_id
    api_key = settings.yandex_api_key
    if folder_id and api_key and api_key.get_secret_value().strip():
        with YandexClient(folder_id, api_key) as client:
            reply = answer_question(HRRepository(session), client, conversation, body.question)
        if reply.content:
            repository.insert_message(
                conversation,
                reply.content,
                role="assistant",
                plan=reply.analysis_plan,
                result=reply.result_data | {"question_id": message.id},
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
            "content": {TEMPLATE_CONTENT_TYPE: {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
def download_data_template() -> FileResponse:
    template = files("backend.templates").joinpath(TEMPLATE_FILENAME)
    return FileResponse(template, filename=TEMPLATE_FILENAME, media_type=TEMPLATE_CONTENT_TYPE)


@protected_router.post(
    "/data/import",
    tags=["data"],
    summary="Заменить кадровые данные из XLSX",
    responses={403: {"model": ErrorResponse}, 413: {"model": ErrorResponse}},
)
def import_hr_data(file: Annotated[UploadFile, File()], session: SessionDep, current_session: CurrentSession) -> dict[str, int]:
    if current_session.user.role not in {"admin", "super_admin"}:
        raise HTTPException(status_code=403, detail="Импорт кадровых данных доступен администраторам.")
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(status_code=422, detail="Загрузите файл с расширением .xlsx.")
    data = parse_workbook(file.file)
    counts = replace_hr_data(session, data)
    session.commit()
    return counts


@protected_router.get("/enterprises/{enterprise_id}/departments")
def list_departments(enterprise_id: int, session: SessionDep) -> list[ReferenceItem]:
    repository = HRRepository(session)
    require_hr_scope(repository, enterprise_id)
    return [ReferenceItem.model_validate(item) for item in repository.get_departments(enterprise_id)]


@protected_router.get("/metrics")
def list_metrics() -> list[Metric]:
    return [Metric.model_validate(item) for item in METRICS]


@protected_router.get("/metrics/{metric_code}")
def get_metric(metric_code: str, query: Annotated[MetricQuery, Query()], session: SessionDep) -> MetricResult:
    if metric_code not in METRICS_BY_CODE:
        raise HTTPException(status_code=404, detail="HR-показатель не найден.")

    repository = HRRepository(session)
    require_hr_scope(repository, query.enterprise_id, query.department_id)
    return calculate_metric_result(
        repository,
        metric_code,
        query.enterprise_id,
        query.period_start,
        query.date_to,
        department_id=query.department_id,
        comparison=query.comparison_period,
    )


@protected_router.post("/statistics/{operation}")
def get_statistics(
    operation: statistics_service.StatisticOperation, body: StatisticsQuery, session: SessionDep
) -> statistics_service.StatisticsResult:
    result = statistics_service.calculate_statistics(operation, HRRepository(session), body.parameters)
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ENTERPRISE_NOT_FOUND_MESSAGE)
    return result


router.include_router(auth_router)
router.include_router(users_router)
router.include_router(protected_router)
