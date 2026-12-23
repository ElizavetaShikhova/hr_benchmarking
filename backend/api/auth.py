from contextlib import suppress
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib.exceptions import HashVerificationError, UnknownHashError
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, contains_eager

from backend.api.schemas import AccessToken, Credentials, ErrorResponse, UserProfile
from backend.constants.app import AUTH_SESSION_LIFETIME_SECONDS
from backend.constants.users import SUPER_ADMIN_REQUIRED_MESSAGE
from backend.database import get_session
from backend.models import AuthSession, User, password_hasher

auth_router = APIRouter(prefix="/auth", tags=["auth"], responses={401: {"model": ErrorResponse}})
bearer = HTTPBearer(auto_error=False, scheme_name="BearerAuth")
DUMMY_PASSWORD_HASH = password_hasher.hash(token_urlsafe(32))
SessionDep = Annotated[Session, Depends(get_session)]
BearerCredentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]


def unauthorized(detail: str = "Требуется вход в аккаунт.") -> HTTPException:
    return HTTPException(status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"})


def hash_token(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def get_current_session(credentials: BearerCredentials, session: SessionDep) -> AuthSession:
    if credentials is None:
        raise unauthorized()
    query = (
        select(AuthSession)
        .join(AuthSession.user)
        .options(contains_eager(AuthSession.user).load_only(User.email, User.role, User.created_at))
        .where(
            AuthSession.token_hash == hash_token(credentials.credentials),
            AuthSession.expires_at > func.now(),
            User.is_active.is_(True),
        )
    )
    auth_session = session.scalar(query)
    if auth_session is None:
        raise unauthorized()
    return auth_session


CurrentSession = Annotated[AuthSession, Depends(get_current_session)]


def require_super_admin(current_session: CurrentSession) -> None:
    if current_session.user.role != "super_admin":
        raise HTTPException(status_code=403, detail=SUPER_ADMIN_REQUIRED_MESSAGE)


@auth_router.post("/login")
def login(credentials: Credentials, session: SessionDep, response: Response) -> AccessToken:
    query = select(User).where(User.email == credentials.email.casefold(), User.is_active.is_(True)).with_for_update()
    user = session.scalar(query)
    password_hash = user.password_hash if user else DUMMY_PASSWORD_HASH
    matches = False
    with suppress(UnknownHashError, HashVerificationError):
        matches = password_hasher.verify(credentials.password.get_secret_value(), password_hash)
    if user is None or not matches:
        raise unauthorized("Неверный email или пароль.")

    session.execute(delete(AuthSession).where(AuthSession.expires_at <= func.now()))
    token = token_urlsafe(32)
    access_token = AccessToken(access_token=token, expires_in=AUTH_SESSION_LIFETIME_SECONDS, role=user.role)
    expires_at = datetime.now(UTC) + timedelta(seconds=AUTH_SESSION_LIFETIME_SECONDS)
    session.add(AuthSession(token_hash=hash_token(token), user_id=user.id, expires_at=expires_at))
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return access_token


@auth_router.get("/me")
def get_profile(current_session: CurrentSession) -> UserProfile:
    return UserProfile.model_validate(current_session.user)


@auth_router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(current_session: CurrentSession, session: SessionDep) -> Response:
    session.delete(current_session)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def handle_auth_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    if request.scope.get("endpoint") is login or "users" in request.scope["route"].tags:
        errors = [{"type": error["type"], "loc": error["loc"], "msg": error["msg"]} for error in exc.errors()]
        exc = RequestValidationError(errors)
    return await request_validation_exception_handler(request, exc)
