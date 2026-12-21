from collections.abc import Sequence
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models import Conversation, Message


class ConversationRepository:
    def __init__(self, session: Session, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    def create(self) -> Conversation:
        conversation = Conversation(user_id=self.user_id)
        self.session.add(conversation)
        self.session.flush()
        return conversation

    def list(self) -> Sequence[Conversation]:
        query = select(Conversation).where(Conversation.user_id == self.user_id)
        return self.session.scalars(query.order_by(Conversation.updated_at.desc(), Conversation.id.desc())).all()

    def get(self, conversation_id: int, for_update: bool = False) -> Conversation | None:
        query = select(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == self.user_id)
        return self.session.scalar(query.with_for_update() if for_update else query)

    def insert_message(
        self,
        conversation: Conversation,
        content: str,
        role: Literal["user", "assistant"] = "user",
        analysis_plan: dict[str, object] | None = None,
        result_data: dict[str, object] | None = None,
    ) -> Message:
        message = Message(
            conversation_id=conversation.id, role=role, content=content, analysis_plan=analysis_plan, result_data=result_data
        )
        self.session.add(message)
        conversation.updated_at = func.now()
        self.session.flush()
        return message
