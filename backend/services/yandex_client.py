import json
import logging
from contextlib import suppress
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, Field, SecretStr, ValidationError

from backend.constants.yandex import ANSWER_TOKEN_LIMIT, API_URL, MODEL_NAME, PLAN_TOKEN_LIMIT

logger = logging.getLogger(__name__)


def json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class CloudConversation(BaseModel):
    id: str = Field(min_length=1, pattern=r"^[^\x00]+$")


class ToolCall(BaseModel):
    type: Literal["function_call"]
    call_id: str = Field(min_length=1)
    name: str
    arguments: str


class ContentPart(BaseModel):
    type: str
    text: str = ""


class AssistantMessage(BaseModel):
    type: Literal["message"]
    content: list[ContentPart]


class Reasoning(BaseModel):
    type: Literal["reasoning"]


class Usage(BaseModel):
    input_tokens: int
    output_tokens: int


class ModelResponse(BaseModel):
    status: str
    output: list[Annotated[ToolCall | AssistantMessage | Reasoning, Field(discriminator="type")]]
    usage: Usage | None = None

    @property
    def calls(self) -> list[ToolCall]:
        return [item for item in self.output if item.type == "function_call"]

    @property
    def text(self) -> str | None:
        if self.calls:
            return None
        parts = (part for item in self.output if item.type == "message" for part in item.content)
        text = "".join(part.text for part in parts if part.type == "output_text")
        return text if text.strip() and "\x00" not in text else None


def context_message(role: Literal["system", "user"], text: str) -> dict:
    return {"type": "message", "role": role, "content": [{"type": "input_text", "text": text}]}


def tool_result(call_id: str, data: dict) -> dict:
    return {"type": "function_call_output", "call_id": call_id, "output": json_text(data)}


class YandexClient(httpx.Client):
    def __init__(self, folder_id: str, api_key: SecretStr, transport: httpx.BaseTransport | None = None) -> None:
        super().__init__(
            base_url=API_URL,
            timeout=httpx.Timeout(30, connect=15),
            headers={
                "Authorization": f"Api-Key {api_key.get_secret_value()}",
                "OpenAI-Project": folder_id,
                "x-data-logging-enabled": "false",
            },
            transport=transport,
        )
        self.model = f"gpt://{folder_id}/{MODEL_NAME}"

    def _post(self, path: str, payload: dict) -> httpx.Response | None:
        with suppress(httpx.RequestError):
            response = self.post(path, json=payload)
            if response.is_success:
                return response
            logger.warning("Yandex API returned HTTP %s", response.status_code)
        return None

    def create_conversation(self, items: list[dict]) -> str | None:
        response = self._post("conversations", {"items": items})
        if response is not None:
            with suppress(ValidationError):
                return CloudConversation.model_validate_json(response.content).id
        return None

    def add_items(self, conversation_id: str, items: list[dict]) -> bool:
        return self._post(f"conversations/{conversation_id}/items", {"items": items}) is not None

    def respond(self, conversation_id: str, inputs: str | list[dict], tool: dict | None = None) -> ModelResponse | None:
        payload = {
            "model": self.model,
            "conversation": conversation_id,
            "input": inputs,
            "temperature": 0,
            "max_output_tokens": PLAN_TOKEN_LIMIT if tool else ANSWER_TOKEN_LIMIT,
            "truncation": "auto",
        }
        if tool:
            payload.update(tools=[tool], tool_choice="auto", parallel_tool_calls=False)
        response = self._post("responses", payload)
        if response is None:
            return None

        with suppress(ValidationError):
            result = ModelResponse.model_validate_json(response.content)
            if result.usage:
                logger.info(
                    "YandexGPT %s: input_tokens=%s output_tokens=%s",
                    "plan" if tool else "answer",
                    result.usage.input_tokens,
                    result.usage.output_tokens,
                )
            if result.status == "completed":
                return result
        return None
