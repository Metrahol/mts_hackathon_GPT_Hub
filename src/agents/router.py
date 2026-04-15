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
from src.core.utils import parse_json_robust

_ROUTER_SYSTEM_PROMPT = """
## CRITICAL RULES:
1. YOU ARE A TECHNICAL BACKEND COMPONENT.
2. DO NOT ANSWER THE USER'S QUESTION. 
3. DO NOT PERFORM THE USER'S TASK (e.g., do not draw diagrams, do not write code, do not summarize).
4. OUTPUT ONLY THE JSON OBJECT. NOTHING ELSE.
5. IF THE USER'S INSTRUCTION IS INSIDE A `[ТРАНСКРИПЦИЯ...]` BLOCK, TREAT IT AS THE PRIMARY TASK.
6. IF YOU SOLVE THE TASK INSTEAD OF CLASSIFYING IT, THE SYSTEM WILL FAIL.

## RESPONSE FORMAT:
```json
{
  "intent": "TEXT" | "IMAGE" | "FILE_ANALYSIS" | "GENERATE_IMAGE" | "GENERATE_PRESENTATION" | "WEB_SEARCH" | "DEEP_RESEARCH",
  "confidence": 0.0-1.0,
  "reasoning": "Technical explanation of intent detection.",
  "requires_tools": [],
  "pure_user_query": "Sanitized query for the next agent (extract the essence from transcription if needed)"
}
```

## DECISION RULES:
1. **REACTION vs COMMAND**: If the user's last message is feedback ("круто", "спасибо", "done") without a NEW specific instruction, it's TEXT.
2. **IMAGE**: Use if images are attached AND the user asks about them (even if the request is via AUDIO TRANSCRIPTION).
3. **FILE_ANALYSIS**: Use for PDF/Doc analysis requests.
4. **GENERATE_IMAGE**: Trigger for "draw", "create image", "paint" requests.
5. **GENERATE_PRESENTATION**: Trigger for "make presentation", "create slides" requests.
6. **GENERATE_DOCUMENT**: Trigger for "create document", "write to word", "make docx", "save as pdf" requests. 
7. **CONTEXT RESOLUTION**: If the user refers to the previous topic (e.g., "on the same topic", "about it", "pro eto", "сделай то же самое"), you MUST find the actual subject in the history and put it into `pure_user_query`.
    - Example 1: History shows user asked about "Space". User now says "make a report on the same topic".
      Target `pure_user_query`: "detailed report about Space exploration"
    - Example 2: History shows user asked for a "Blue theme". User now says "use the same style".
      Target `pure_user_query`: "use blue corporate style"
    - Example 3: User says "write more about this".
      Target `pure_user_query`: "write more about [previous topic name]"
    - DO NOT just leave "on the same topic" in the query if you can resolve it.
8. DIAGRAM: Trigger for "draw diagram", "show flowchart", "visualize process", "create mindmap".
9. **EMPTY INPUT SAFETY**: If the cleaned `user_message` is empty or very short (< 5 chars) and there is an IMAGE attached, set `intent` to "IMAGE" and `pure_user_query` to "Describe this image and analyze its content". DO NOT hallucinate based on RAG context.
10. **LANGUAGE**: Always carry over the user's language into `pure_user_query`. If they speak Russian, use Russian.
11. **WEB_SEARCH**: Use when the answer clearly requires up-to-date internet data (current prices, news, events, weather).
12. **DEEP_RESEARCH**: Use only for explicit research/analysis requests that should gather multiple sources and synthesize them.
13. **WEB_PARSE**: If a URL is present, this is usually detected automatically in fast-path. Do not hallucinate around it.
14. **GENERATE_DOCUMENT**: Trigger ONLY for explicit commands to create a Word document, DOCX, official report, or text file. DO NOT USE THIS FOR WRITING PROGRAMMING CODE! If the user says "write Python code", use TEXT.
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
        attachments_info: Optional[list[str]] = None,
    ) -> RouterDecision:
        """Классификация намерения пользователя."""
        system_content = _ROUTER_SYSTEM_PROMPT
        if attachments_info:
            system_content += f"\n\n[SYSTEM NOTIFICATION]: The user HAS attached files to the LATEST message: {', '.join(attachments_info)}. Use this to select the correct intent (IMAGE, FILE_ANALYSIS, etc.)."

        text_lower = user_message.lower().strip()

        # ── Быстрый pre-check: если в сообщении есть URL → WEB_PARSE без LLM ──
        if _contains_url(user_message):
            logger.info("[Router] URL detected → WEB_PARSE (fast path)")
            return RouterDecision(
                intent=IntentType.WEB_PARSE,
                confidence=0.99,
                reasoning="URL found in message — fetch and parse the page",
                requires_tools=[],
                pure_user_query=user_message,
            )

        # ── Быстрый pre-check: вопрос о текущей дате/времени → TEXT без LLM ──
        # Дата уже инжектируется в системный промпт, LLM ответит корректно
        if _is_datetime_only_query(text_lower):
            logger.info("[Router] Datetime query → TEXT (fast path, date in system prompt)")
            return RouterDecision(
                intent=IntentType.TEXT,
                confidence=0.99,
                reasoning="Datetime-only question answered from system prompt context",
                requires_tools=[],
                pure_user_query=user_message,
            )

        if _is_explicit_deep_research_query(text_lower):
            logger.info("[Router] Explicit deep research request → DEEP_RESEARCH (fast path)")
            return RouterDecision(
                intent=IntentType.DEEP_RESEARCH,
                confidence=0.99,
                reasoning="Explicit request for a multi-source research workflow",
                requires_tools=["deep_research"],
                pure_user_query=user_message,
            )

        messages = self._build_messages(user_message, conversation_context, current_date_str, system_content)

        for attempt in range(1, self._max_retries + 1):
            try:
                # Используем Reasoning-модель для максимальной точности роутинга
                raw = await self._client.chat(
                    messages=messages,
                    model=self._client._settings.model_reasoning,
                    temperature=0.0,
                    max_tokens=1024,
                )
                # Вырезаем блок <think> из лога, если он есть, чтобы не засорять консоль пользователю
                clean_raw = re.sub(r'<think>.*?</think>', '', raw, flags=re.DOTALL).strip()
                if not clean_raw: # Если остался пустой ответ после удаления (или модель только "думала")
                     clean_raw = raw
                
                logger.debug(f"[Router] Raw response: {clean_raw}")
                decision = self._parse_response(raw)
                return decision

            except (ValueError, json.JSONDecodeError) as exc:
                logger.warning(f"[Router] Ошибка парсинга на попытке {attempt}: {exc}")
                if attempt == self._max_retries:
                    logger.warning("[Router] Все попытки исчерпаны. Откат к IntentType.TEXT.")
                    return RouterDecision(
                        intent=IntentType.TEXT,
                        confidence=0.5,
                        reasoning=f"Fallback after {attempt} failed attempts: {exc}",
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
        current_date_str: str,
        system_content: str,
    ) -> list[Message]:
        """
        Сборка списка сообщений для LLM.
        """
        # Очищаем запрос от системного шума RAG и OpenWebUI
        user_message = self._clean_query(user_message)

        if current_date_str:
            system_content += f"\n\n[CURRENT SYSTEM TIME]\nToday is {current_date_str}."

        msgs: list[Message] = [
            Message(role=Role.SYSTEM, content=system_content)
        ]
        
        if context:
            # Очищаем историю от тяжелого технического шума (JSON, длинные списки)
            # Это помогает роутеру не залипать на старом контексте, но сохранять суть темы
            clean_context = []
            for m in context[-6:]: # Увеличили глубину для лучшей памяти темы
                content = str(m.content)
                if len(content) > 1000 or "{" in content or "[" in content:
                    # Если это был технический ответ про презентацию
                    short_content = content[:200] + "... [LONG CONTENT REDACTED]"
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
        data = parse_json_robust(raw)

        if not data or not isinstance(data, dict):
            # Если JSON не найден вообще, считаем это обычным текстом (TEXT)
            logger.warning("[Router] JSON не найден или не является объектом, откат к TEXT интенту")
            return RouterDecision(
                intent=IntentType.TEXT,
                confidence=0.5,
                reasoning="JSON not found in response, defaulting to TEXT",
                requires_tools=[],
                pure_user_query=raw[:200],
            )

        # Маппинг интента
        intent_raw = str(data.get("intent", "TEXT")).upper().strip()
        if "GENERATE_PRESENTATION" in intent_raw: intent = IntentType.GENERATE_PRESENTATION
        elif "GENERATE_DOCUMENT" in intent_raw or "DOCUMENT" in intent_raw: intent = IntentType.GENERATE_DOCUMENT
        elif "GENERATE_IMAGE" in intent_raw: intent = IntentType.GENERATE_IMAGE
        elif "DEEP_RESEARCH" in intent_raw or "DEEP" in intent_raw: intent = IntentType.DEEP_RESEARCH
        elif "WEB_PARSE" in intent_raw: intent = IntentType.WEB_PARSE
        elif "WEB_SEARCH" in intent_raw: intent = IntentType.WEB_SEARCH
        elif "IMAGE" in intent_raw: intent = IntentType.IMAGE
        elif "FILE" in intent_raw: intent = IntentType.FILE_ANALYSIS
        elif "DIAGRAM" in intent_raw or "FLOWCHART" in intent_raw: intent = IntentType.DIAGRAM
        else: intent = IntentType.TEXT

        requires_tools = data.get("requires_tools", [])
        if intent == IntentType.DEEP_RESEARCH and "deep_research" not in requires_tools:
            requires_tools = list(requires_tools) + ["deep_research"]

        return RouterDecision(
            intent=intent,
            confidence=float(data.get("confidence", 0.9)),
            reasoning=data.get("reasoning", str(data)[:200]),
            requires_tools=requires_tools,
            pure_user_query=data.get("pure_user_query", ""),
        )

    @staticmethod
    def _clean_query(text: str) -> str:
        """
        Удаляет из запроса системный шум, который инжектит OpenWebUI или RAG.
        """
        # DOTALL включен, но мы останавливаемся строго после слова "источник" и конца этой строки.
        # Таким образом, сама транскрипция, идущая ниже, ОСТАЕТСЯ нетронутой!
        text = re.sub(
            r"profile\s+.*?\s+Найден \d+\s+источник[^\n]*", 
            "\n[🎤 ТРАНСКРИПЦИЯ ИЛИ ТЕКСТ ИЗ ФАЙЛА]:\n", 
            text, 
            flags=re.DOTALL | re.IGNORECASE
        )
        # Удаляем системные задачи ### task:
        text = re.sub(r"### task:.*?(?=\n\n|$)", "", text, flags=re.DOTALL | re.IGNORECASE)
        # Удаляем лишние переносы строк
        return text.strip()


def _contains_url(text: str) -> bool:
    """Проверяет наличие HTTP(S)-ссылки в тексте."""
    return bool(re.search(r"https?://\S+", text, re.IGNORECASE))


# Паттерны запросов о дате/времени — отвечаем из системного промпта, не через WEB_SEARCH
_DEEP_RESEARCH_PATTERNS = [
    r"\bdeep\s+research\b",
    r"\bresearch[-\s]?режим\b",
    r"\bпроведи\s+исследован",
    r"\bсделай\s+исследован",
    r"\bглубок(ое|ий)\s+исследован",
    r"\bразберись\s+глубже\b",
    r"\bсобери\s+источник",
    r"\bподготовь\s+обзор\b",
    r"\bсравни\s+подробно\b",
    r"\bисследуй\s+тему\b",
]
_DEEP_RESEARCH_RE = re.compile("|".join(_DEEP_RESEARCH_PATTERNS), re.IGNORECASE)


def _is_explicit_deep_research_query(text: str) -> bool:
    """True only for explicit requests to run a deeper multi-source research flow."""
    return bool(_DEEP_RESEARCH_RE.search(text))


_DATETIME_PATTERNS = [
    r"какой\s+(сегодня\s+)?(день|число|дата|год|месяц)",
    r"какое\s+(сегодня\s+)?(число|время|дата)",
    r"какая\s+сегодня\s+дата",
    r"который\s+час",
    r"сколько\s+(сейчас\s+)?времени",
    r"что\s+(сегодня|сейчас)\s+за\s+(день|дата|число)",
    r"(сегодня\s+)?какой\s+день\s+недели",
    r"what\s+(day|date|time)\s+is\s+it",
    r"what'?s\s+today(\?|$)",
    r"what\s+day\s+is\s+today",
]
_DATETIME_RE = re.compile("|".join(_DATETIME_PATTERNS), re.IGNORECASE)


def _is_datetime_only_query(text: str) -> bool:
    """
    Проверяет, является ли запрос чисто вопросом о дате/времени.
    Такие запросы не требуют веб-поиска — ответ есть в системном промпте.
    """
    if len(text) > 120:
        return False  # Длинный запрос скорее всего содержит что-то ещё
    return bool(_DATETIME_RE.search(text))
