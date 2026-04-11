"""
src/agents/orchestrator.py
─────────────────────────────────────────────────────────────
Главный оркестратор — единая точка входа для всех чат-запросов.

Жизненный цикл запроса:
  1. Быстрый обход (Fast Task Bypass) → задачи OpenWebUI (заголовки, вопросы) идут сразу в модель.
  2. Память (RAG)        → получение фактов о пользователе из ChromaDB.
  3. Роутер интентов     → классификация запроса и выбор инструментов.
  4. Выполнение инструментов → запуск вспомогательных инструментов (если есть).
  5. Генерация LLM       → сборка промпта со всеми данными и вызов основной модели.
  6. Извлечение фактов   → фоновое обновление памяти (не блокирует ответ).
"""

from __future__ import annotations

import asyncio
import datetime
import httpx
import time
from dataclasses import dataclass, field
from typing import AsyncIterator, Optional

from loguru import logger

from src.agents.memory_agent import ContextInjector, FactExtractor
from src.agents.router import IntentRouter
from src.config import get_settings
from src.core.models import (
    ChatRequest,
    ChatResponse,
    IntentType,
    MemoryContext,
    Message,
    Role,
    RouterDecision,
)
from src.core.mws_client import MWSClient
from src.storage.chroma_store import ChromaMemoryStore

_settings = get_settings()

# ── Базовый системный промпт (English) ─────────────────────
_BASE_SYSTEM_PROMPT = """\
You are an Intelligent AI Workspace assistant powered by MWS GPT.
You are helpful, precise, and honest. When you don't know something, say so.
If long-term memory facts are provided below, personalise your response accordingly
but do NOT explicitly reference the memory system to the user.
IMPORTANT: Always respond in the language used by the user.\
"""

# ── Ключевые слова для системных задач OpenWebUI ───────────
_INTERNAL_TASK_SIGNALS = [
    "create a concise",
    "suggest 3-5 relevant follow-up",
    "title generation",
    "system task",
]


@dataclass
class _RequestContext:
    """Общий контекст запроса (собирается перед генерацией ответа)."""
    memory_ctx: MemoryContext
    decision: RouterDecision
    tool_context: str = ""
    tools_used: list[str] = field(default_factory=list)
    current_date_str: str = ""


class WorkspaceOrchestrator:
    """
    Основной оркестратор пайплайна.
    """

    def __init__(self, client: MWSClient, store: ChromaMemoryStore) -> None:
        self._client = client
        self._store = store
        self._router = IntentRouter(client)
        self._injector = ContextInjector(client, store)
        self._extractor = FactExtractor(client, store)

    # ── Публичные методы: стандартный ответ ──────────────────

    async def process(self, request: ChatRequest) -> ChatResponse:
        """
        Обработка ChatRequest и возврат полного ChatResponse.
        """
        t_start = time.monotonic()
        user_message = request.last_user_message
        logger.info(
            f"[Orchestrator] Обработка запроса | user={request.user_id[:8]}"
        )

        # 1. Быстрый обход системных задач
        if self._is_internal_task(user_message):
            reply = await self._client.chat(
                messages=request.messages, model="mws-gpt-alpha", max_tokens=200
            )
            return ChatResponse(
                session_id=request.session_id,
                intent=IntentType.TEXT,
                content=reply,
                facts_injected=[],
                tools_used=[],
                latency_ms=(time.monotonic() - t_start) * 1000,
            )

        # 2–4. Подготовка контекста
        ctx = await self._prepare_context(request)

        # 5. Сборка промпта и генерация ответа
        system_prompt = self._build_system_prompt(ctx)
        raw_msgs = self._assemble_messages(system_prompt, request.messages, ctx.tool_context)

        # Выбор модели: если есть изображения, используем Vision-модель, иначе основную
        target_model = _settings.model_vision if request.has_images else _settings.model_general

        reply = await self._client.chat(
            messages=raw_msgs,
            model=target_model,
            temperature=0.7,
            max_tokens=4000,
            intent=ctx.decision.intent,
        )

        # 6. Фоновое извлечение новых фактов
        asyncio.create_task(
            self._extractor.extract_and_store(
                user_id=request.user_id,
                user_message=ctx.decision.pure_user_query or user_message,
                assistant_reply=reply,
                existing_facts=ctx.memory_ctx.facts,
            )
        )

        latency = (time.monotonic() - t_start) * 1000
        return ChatResponse(
            session_id=request.session_id,
            intent=ctx.decision.intent,
            content=reply,
            facts_injected=[f.content for f in ctx.memory_ctx.facts],
            tools_used=ctx.tools_used,
            latency_ms=latency,
        )

    # ── Публичные методы: стриминг ───────────────────────────────

    async def process_stream(self, request: ChatRequest) -> AsyncIterator[str]:
        """
        Стриминговая версия обработки запроса.
        """
        user_message = request.last_user_message

        # 1. Быстрый обход системных задач
        if self._is_internal_task(user_message):
            async for chunk in self._client.chat_stream(
                messages=request.messages, model="mws-gpt-alpha", max_tokens=200
            ):
                yield chunk
            return

        # 2–4. Подготовка контекста
        ctx = await self._prepare_context(request)
        user_message = ctx.decision.pure_user_query

        # === ПЕРЕХВАТ ГЕНЕРАЦИИ ИЗОБРАЖЕНИЙ ===
        if ctx.decision.intent == IntentType.GENERATE_IMAGE:
            yield "🎨 *Рисую изображение, подождите пару секунд...*\n\n"
            try:
                img_data = await self._perform_image_generation(
                    prompt=ctx.decision.pure_user_query, 
                    model=_settings.model_image_gen
                )
                yield f"![Сгенерированное изображение]({img_data})\n"
            except Exception as exc:
                logger.error(f"[Orchestrator] Image generation failed: {exc}")
                yield f"❌ **Ошибка генерации:** {exc}"
            return # ОСТАНАВЛИВАЕМ СТРИМИНГ ТЕКСТА

        # 5. Стриминг ответа
        system_prompt = self._build_system_prompt(ctx)
        messages_for_llm = self._assemble_messages(system_prompt, request.messages, ctx.tool_context)

        # Выбор модели для стриминга
        target_model = _settings.model_vision if request.has_images else _settings.model_general

        full_reply_parts: list[str] = []
        async for chunk in self._client.chat_stream(
            messages=messages_for_llm,
            model=target_model,
            intent=ctx.decision.intent,
        ):
            full_reply_parts.append(chunk)
            yield chunk

        # 6. Фоновое извлечение фактов
        asyncio.create_task(
            self._extractor.extract_and_store(
                user_id=request.user_id,
                user_message=ctx.decision.pure_user_query or user_message,
                assistant_reply="".join(full_reply_parts),
                existing_facts=ctx.memory_ctx.facts,
            )
        )

    async def _perform_image_generation(self, prompt: str, model: str) -> str:
        """Вызов MWS API для генерации картинки в base64."""
        settings = get_settings()
        base_url = settings.mws_base_url.rstrip("/")
        headers = {
            "Authorization": f"Bearer {settings.mws_api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "prompt": prompt,
            "n": 1,
            "size": "1024x1024",
            "response_format": "b64_json"
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(f"{base_url}/images/generations", json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
            if "data" in data and len(data["data"]) > 0:
                b64 = data["data"][0].get("b64_json")
                if b64:
                    return f"data:image/png;base64,{b64}"
            raise ValueError("No base64 data in response")

    # ── Приватные методы: этапы пайплайна ─────────────────────

    async def _prepare_context(self, request: ChatRequest) -> _RequestContext:
        """
        Выполняет поиск в памяти, роутинг и запуск инструментов.
        """
        user_message = request.last_user_message
        current_date_str = datetime.datetime.now().strftime("%A, %d %B %Y %H:%M")

        # Шаг 2: Поиск в долгосрочной памяти
        memory_ctx = await self._injector.get_memory_context(
            user_id=request.user_id,
            query_text=user_message,
        )

        # Шаг 3: Классификация интента (роутинг)
        decision = await self._router.classify(
            user_message=user_message,
            conversation_context=request.messages[:-1],
            current_date_str=current_date_str,
        )

        # Vision Lock
        if (
            request.has_images
            and decision.intent not in (IntentType.IMAGE, IntentType.FILE_ANALYSIS, IntentType.GENERATE_IMAGE)
        ):
            decision.intent = IntentType.IMAGE

        # Шаг 4: Выполнение инструментов
        ctx = _RequestContext(
            memory_ctx=memory_ctx,
            decision=decision,
            current_date_str=current_date_str,
        )
        await self._execute_tools(ctx, decision.pure_user_query or user_message)

        return ctx

    async def _execute_tools(self, ctx: _RequestContext, search_query: str) -> None:
        """
        Запуск инструментов на основе решения роутера.
        """
        # Веб-поиск удален по требованию пользователя
        
        if "deep_research" in ctx.decision.requires_tools:
            logger.info("[Orchestrator] Запрошено глубокое исследование (не реализовано)")

    # ── Приватные помощники ──────────────────────────────────

    @staticmethod
    def _is_internal_task(user_message: str) -> bool:
        """Проверка на системные задачи OpenWebUI."""
        lowered = user_message.lower().strip()
        return lowered.startswith("### task:") or any(s in lowered for s in _INTERNAL_TASK_SIGNALS)

    @staticmethod
    def _build_system_prompt(ctx: _RequestContext) -> str:
        """Сборка финального системного промпта."""
        parts = [
            _BASE_SYSTEM_PROMPT,
            f"\n\n[CURRENT DATE & TIME]\nToday is {ctx.current_date_str}.",
        ]

        if ctx.tool_context or ctx.decision.intent == IntentType.FILE_ANALYSIS:
            parts.append(
                "\n\n[FILE GUIDELINES]\n"
                "1. You have been provided with source data or file content below. USE IT.\n"
                f"2. You MUST extract the exact value corresponding to TODAY'S DATE ({ctx.current_date_str}).\n"
                "3. CRITICAL: If the provided document/context DOES NOT contain the answer, answer seamlessly using your internal knowledge. DO NOT say 'I did not find this in the context'."
            )

        memory_block = ctx.memory_ctx.to_system_prompt_block()
        if memory_block:
            parts.append(f"\n\n{memory_block}")

        return "".join(parts)

    @staticmethod
    def _assemble_messages(
        system_prompt: str,
        history: list[Message],
        tool_context: str = "",
    ) -> list[Message]:
        """Сборка списка сообщений для LLM."""
        msgs: list[Message] = [Message(role=Role.SYSTEM, content=system_prompt)]

        if tool_context:
            msgs.append(
                Message(
                    role=Role.USER,
                    content=(
                        "### SYSTEM CONTEXT / SOURCE DATA\n"
                        f"{tool_context}\n\n"
                        "Use the data above to answer my next questions. "
                        "Do not acknowledge receiving this data."
                    ),
                )
            )

        return msgs + list(history)

    def _scrub_external_context(self, text: str) -> str:
        """
        МЫ БОЛЬШЕ НИЧЕГО НЕ ВЫРЕЗАЕМ! 
        OpenWebUI теперь сам шлет правильные правила через наш умный шаблон.
        """
        return text
