from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, defer

from backend.api.auth import SessionDep, require_super_admin
from backend.api.schemas import ErrorResponse, ManagedUser, UserCreate, UserPasswordChange, UserPromotion, UserRoleChange
from backend.constants.users import (
    ALREADY_ADMIN_MESSAGE,
    ALREADY_SUPER_ADMIN_MESSAGE,
    EMAIL_ALREADY_EXISTS_MESSAGE,
    SUPER_ADMIN_DELETE_FORBIDDEN_MESSAGE,
    SUPER_ADMIN_ROLE_PROTECTED_MESSAGE,
    USER_EMAIL_NOT_FOUND_MESSAGE,
    USER_NOT_FOUND_MESSAGE,
)
from backend.models import AuthSession, User, UserRole

users_router = APIRouter(
    prefix="/users",
    tags=["users"],
    dependencies=[Depends(require_super_admin)],
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}},
)


def get_user_for_update(user_id: int, session: Session) -> User:
    user = session.scalar(select(User).where(User.id == user_id).with_for_update())
    if user is None:
        raise HTTPException(status_code=404, detail=USER_NOT_FOUND_MESSAGE)
    return user


def save_user_role(user: User, role: UserRole, session: Session) -> ManagedUser:
    user.role = role
    result = ManagedUser.model_validate(user)
    session.commit()
    return result


@users_router.get("")
def list_users(session: SessionDep) -> list[ManagedUser]:
    query = select(User).options(defer(User.password_hash)).order_by(User.id)
    return [ManagedUser.model_validate(user) for user in session.scalars(query)]


@users_router.post("", status_code=status.HTTP_201_CREATED)
def create_user(body: UserCreate, session: SessionDep) -> ManagedUser:
    user = session.scalar(
        insert(User)
        .values(email=body.email.casefold(), password_hash=body.password_hash.get_secret_value(), role=body.role)
        .on_conflict_do_nothing(index_elements=[User.email])
        .returning(User)
    )
    if user is None:
        raise HTTPException(status_code=409, detail=EMAIL_ALREADY_EXISTS_MESSAGE)
    result = ManagedUser.model_validate(user)
    session.commit()
    return result


@users_router.post("/admin", responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}})
def promote_user(body: UserPromotion, session: SessionDep) -> ManagedUser:
    user = session.scalar(select(User).where(User.email == body.email.casefold()).with_for_update())
    if user is None:
        raise HTTPException(status_code=404, detail=USER_EMAIL_NOT_FOUND_MESSAGE)
    if user.role == "admin":
        raise HTTPException(status_code=409, detail=ALREADY_ADMIN_MESSAGE)
    if user.role == "super_admin":
        raise HTTPException(status_code=409, detail=ALREADY_SUPER_ADMIN_MESSAGE)
    return save_user_role(user, "admin", session)


@users_router.patch("/{user_id}/role")
def change_user_role(user_id: int, body: UserRoleChange, session: SessionDep) -> ManagedUser:
    user = get_user_for_update(user_id, session)
    if user.role == "super_admin":
        raise HTTPException(status_code=403, detail=SUPER_ADMIN_ROLE_PROTECTED_MESSAGE)
    return save_user_role(user, body.role, session)


@users_router.patch("/{user_id}/password", status_code=status.HTTP_204_NO_CONTENT)
def change_user_password(user_id: int, body: UserPasswordChange, session: SessionDep) -> Response:
    user = get_user_for_update(user_id, session)
    user.password_hash = body.password_hash.get_secret_value()
    session.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@users_router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(user_id: int, session: SessionDep) -> Response:
    user = get_user_for_update(user_id, session)
    if user.role == "super_admin":
        raise HTTPException(status_code=403, detail=SUPER_ADMIN_DELETE_FORBIDDEN_MESSAGE)
    session.delete(user)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
