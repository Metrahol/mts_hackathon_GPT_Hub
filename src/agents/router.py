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
Analyze the user's latest message and dialogue history to determine intent.

## INTENT TYPES:
- TEXT: Greetings, general chat, or APPRECIATION of previous work (thanks, cool, great, done).
- IMAGE: Analysis of an attached image or photo.
- FILE_ANALYSIS: Analyzing or summarizing attached documents (PDF, TXT, CSV).
- GENERATE_IMAGE: Explicit request to draw, create, or generate a NEW image.
- GENERATE_PRESENTATION: Explicit request to create, build, or generate a NEW presentation/slides.

## RESPONSE FORMAT:
You MUST return ONLY a JSON object:
{
  "intent": "TEXT" | "IMAGE" | "FILE_ANALYSIS" | "GENERATE_IMAGE" | "GENERATE_PRESENTATION",
  "confidence": 0.0-1.0,
  "reasoning": "Briefly explain the intent detection, focusing on why it is either a NEW command or just reaction.",
  "requires_tools": [],
  "pure_user_query": "Extracted topic/prompt for generation tasks"
}

## DECISION RULES:
1. **REACTION vs COMMAND**: If the user's last message is feedback ("круто", "спасибо", "done") without a NEW specific instruction, it's TEXT.
2. **EXPLICIT TASK**: Trigger GENERATE_PRESENTATION only if the LAST message contains a direct request like "сделай", "создай", "презентация".
3. **CONTEXT**: Use history only to resolve context (like "about that"). Never use history to repeat a previous task.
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
                # Используем Reasoning-модель для максимальной точности роутинга
                raw = await self._client.chat(
                    messages=messages,
                    model=self._client._settings.model_reasoning,
                    temperature=0.0,
                    max_tokens=1024,
                )
                logger.debug(f"[Router] Raw response: {raw}") # Логируем для отладки
                decision = self._parse_response(raw)
                return decision

            except (ValueError, json.JSONDecodeError) as exc:
                logger.warning(f"[Router] Ошибка парсинга на попытке {attempt}: {exc}")
                if attempt == self._max_retries:
                    # Если не удалось распарсить, но в тексте есть упоминания файлов/фото
                    lower_msg = user_message.lower()
                    if any(kw in lower_msg for kw in ("файл", "документ", "составь", "суммаризи")):
                        intent = IntentType.FILE_ANALYSIS
                    elif any(kw in lower_msg for kw in ("нарисуй", "рисуй", "сгенерируй", "картинк", "фото")):
                        # Если есть "нарисуй" - это генерация, а не просто анализ картинки
                        intent = IntentType.GENERATE_IMAGE if "рисуй" in lower_msg or "сгенерируй" in lower_msg else IntentType.IMAGE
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
        # Очищаем запрос от системного шума RAG и OpenWebUI
        user_message = self._clean_query(user_message)

        if current_date_str:
            system_content += f"\n\n[CURRENT SYSTEM TIME]\nToday is {current_date_str}."

        msgs: list[Message] = [
            Message(role=Role.SYSTEM, content=system_content)
        ]
        
        if context:
            # Очищаем историю от тяжелого технического шума (JSON, длинные списки)
            # Это помогает роутеру не залипать на старом контексте
            clean_context = []
            for m in context[-4:]:
                content = str(m.content)
                if len(content) > 500 or "{" in content or "[" in content:
                    # Если это был технический ответ про презентацию
                    short_content = content[:100] + "... [LONG CONTENT REDACTED]"
                    clean_context.append(Message(role=m.role, content=short_content))
                else:
                    clean_context.append(m)
            msgs.extend(clean_context)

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
            
            if "GENERATE_IMAGE" in intent_raw: intent = IntentType.GENERATE_IMAGE
            elif "PRESENTATION" in intent_raw or "ПРЕЗЕНТАЦ" in intent_raw.upper(): intent = IntentType.GENERATE_PRESENTATION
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

    @staticmethod
    def _clean_query(text: str) -> str:
        """
        Удаляет из запроса системный шум, который инжектит OpenWebUI или RAG.
        """
        # Удаляем блоки profile/test и инъекции RAG
        text = re.sub(r"profile\s+.*?\s+Найден \d+ источник.*?(?=\n\n|$)", "", text, flags=re.DOTALL | re.IGNORECASE)
        # Удаляем системные задачи ### task:
        text = re.sub(r"### task:.*?(?=\n\n|$)", "", text, flags=re.DOTALL | re.IGNORECASE)
        # Удаляем лишние переносы строк
        return text.strip()
