"""
src/agents/router.py
─────────────────────────────────────────────────────────────
Умный роутер интентов — классифицирует каждое входящее сообщение.
"""

from __future__ import annotations

import json
import re
from typing import Optional

from loguru import logger

from src.core.models import IntentType, Message, Role, RouterDecision
from src.core.mws_client import MWSClient

# ── Системный промпт (English) ──────────────
_ROUTER_SYSTEM_PROMPT = """You are a highly intelligent intent router for AI Workspace.
Analyze the user's latest message and dialogue history to determine intent and tools.

INTENT TYPES:
- TEXT: General conversation, greetings, simple Q&A based on your knowledge.
- IMAGE: Analysis of an attached image or photo.
- FILE_ANALYSIS: User refers to an attached document (PDF, TXT, CSV) or asks to analyze file content.
- GENERATE_IMAGE: User asks to draw, create, or generate a NEW image based on a prompt.

AVAILABLE TOOLS:
- deep_research: Use for multi-step deep research into a topic.

RULES:
1. The response MUST be strictly in JSON format.

Response format:
{
  "intent": "TEXT" | "IMAGE" | "FILE_ANALYSIS" | "GENERATE_IMAGE",
  "confidence": <float 0.0–1.0>,
  "reasoning": "your step-by-step reasoning",
  "requires_tools": ["<tool1>"],
  "pure_user_query": "Cleaned user text. Exclude XML tags, <context> blocks, or system tasks like '### Task:'"
}

## Decision Rules
1. If user explicitly asks to draw/generate an image -> GENERATE_IMAGE.
2. If user uploaded an image and asks what is on it -> IMAGE.
3. If specifically asking about a loaded file (summarize, read) -> FILE_ANALYSIS.
4. Greetings or general talk -> TEXT.
5. Default -> TEXT.

Think step-by-step in "reasoning". Then choose ONE label.
"""


class IntentRouter:
    """
    Классификатор интентов.
    """

    def __init__(self, client: MWSClient, max_retries: int = 2) -> None:
        self._client = client
        self._max_retries = max_retries

    async def classify(
        self,
        user_message: str,
        conversation_context: Optional[list[Message]] = None,
        current_date_str: str = "",
    ) -> RouterDecision:
        """Классификация намерения пользователя."""
        messages = self._build_messages(user_message, conversation_context, current_date_str)

        for attempt in range(1, self._max_retries + 1):
            try:
                raw = await self._client.chat(
                    messages=messages,
                    model=self._client._settings.model_general,
                    temperature=0.0,
                    max_tokens=512,
                )
                logger.debug(f"[Router] Raw response: {raw}") # Логируем для отладки
                decision = self._parse_response(raw)
                return decision

            except (ValueError, json.JSONDecodeError) as exc:
                logger.warning(f"[Router] Ошибка парсинга на попытке {attempt}: {exc}")
                if attempt == self._max_retries:
                    # Если не удалось распарсить, но в тексте есть упоминания файлов/фото
                    lower_msg = user_message.lower()
                    if "файл" in lower_msg or "документ" in lower_msg:
                        intent = IntentType.FILE_ANALYSIS
                    elif "фото" in lower_msg or "изображ" in lower_msg or "картинк" in lower_msg:
                        intent = IntentType.IMAGE
                    else:
                        intent = IntentType.TEXT
                        
                    return RouterDecision(
                        intent=intent,
                        confidence=0.5,
                        reasoning="Fallback logic based on keywords",
                        requires_tools=[],
                        pure_user_query=user_message,
                    )

        return RouterDecision(
            intent=IntentType.TEXT,
            confidence=0.5,
            reasoning="Unexpected state",
            requires_tools=[],
            pure_user_query=user_message,
        )

    # ── Приватные методы ────────────────────────────────────

    def _build_messages(
        self,
        user_message: str,
        context: Optional[list[Message]],
        current_date_str: str = "",
    ) -> list[Message]:
        system_content = _ROUTER_SYSTEM_PROMPT
        if current_date_str:
            system_content += f"\n\n[CURRENT SYSTEM TIME]\nToday is {current_date_str}."

        msgs: list[Message] = [
            Message(role=Role.SYSTEM, content=system_content)
        ]
        if context:
            msgs.extend(context[-4:])
        msgs.append(Message(role=Role.USER, content=user_message))
        return msgs

    @staticmethod
    def _parse_response(raw: str) -> RouterDecision:
        """
        Извлечение JSON из ответа модели.
        """
        cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()
        cleaned = re.sub(r"```(?:json)?\s*", "", cleaned).strip().rstrip("`").strip()

        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if not match:
            raise ValueError(f"JSON не найден в ответе")

        try:
            data = json.loads(match.group())
            
            intent_raw = str(data.get("intent", "TEXT")).upper().strip()
            
            if "GENERATE" in intent_raw: intent = IntentType.GENERATE_IMAGE
            elif "IMAGE" in intent_raw: intent = IntentType.IMAGE
            elif "FILE" in intent_raw: intent = IntentType.FILE_ANALYSIS
            else: intent = IntentType.TEXT

            return RouterDecision(
                intent=intent,
                confidence=float(data.get("confidence", 0.9)),
                reasoning=data.get("reasoning", cleaned[:200]),
                requires_tools=data.get("requires_tools", []),
                pure_user_query=data.get("pure_user_query", ""),
            )
        except (KeyError, json.JSONDecodeError, ValueError) as exc:
            raise ValueError(f"Некорректный JSON: {exc}")
