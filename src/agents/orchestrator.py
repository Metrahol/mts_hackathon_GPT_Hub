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
import base64
import datetime
import httpx
import json
import os
import platform
import re
import tempfile
import time
from dataclasses import dataclass, field
from io import BytesIO
from typing import AsyncIterator, Optional, Dict

try:
    from pptx import Presentation
except ImportError:
    Presentation = None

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
from src.core.utils import parse_json_robust
from src.utils.hosting import MultiHostUploader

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
    history: list[Message] = field(default_factory=list)
    target_file: str = ""       # Имя файла, о котором спрашивает пользователь
    all_rag_files: list = field(default_factory=list)  # Все файлы в RAG-контексте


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
                messages=request.messages, model=_settings.model_general, max_tokens=200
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
        logger.info(f"[Orchestrator] Вызов основной модели: {target_model} (имеет изображения: {request.has_images})")

        try:
            reply = await self._client.chat(
                messages=raw_msgs,
                model=target_model,
                temperature=0.7,
                max_tokens=4000,
                intent=ctx.decision.intent,
            )
        except Exception as exc:
            logger.warning(f"⚠️ [FALLBACK] Модель {target_model} недоступна ({exc}). Переключаюсь на mws-gpt-alpha...")
            reply = await self._client.chat(
                messages=raw_msgs,
                model="mws-gpt-alpha",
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

    async def process_stream(self, request: ChatRequest, __event_emitter__=None) -> AsyncIterator[str]:
        """
        Стриминговая версия обработки запроса.
        """
        user_message = request.last_user_message

        # 1. Быстрый обход системных задач
        if self._is_internal_task(user_message):
            async for chunk in self._client.chat_stream(
                messages=request.messages, model=_settings.model_general, max_tokens=200
            ):
                yield chunk
            return

        # 2–4. Подготовка контекста
        ctx = await self._prepare_context(request)
        user_message = ctx.decision.pure_user_query

        # === ПЕРЕХВАТ WEB_PARSE (парсинг URL из сообщения) ===
        if ctx.decision.intent == IntentType.WEB_PARSE:
            if __event_emitter__:
                await __event_emitter__({"type": "status", "data": {"description": "🌐 Загружаю страницу...", "done": False}})
            # tool_context уже заполнен в _execute_tools
            # Формируем ответ через LLM с контекстом страницы
            if ctx.tool_context:
                system_prompt = self._build_system_prompt(ctx)
                messages_for_llm = self._assemble_messages(system_prompt, request.messages, ctx.tool_context)
                target_model = _settings.model_general
                if __event_emitter__:
                    await __event_emitter__({"type": "status", "data": {"description": "✅ Страница загружена, анализирую...", "done": True}})
                async for chunk in self._client.chat_stream(
                    messages=messages_for_llm,
                    model=target_model,
                    intent=ctx.decision.intent,
                ):
                    yield chunk
                return
            # Fallback: если парсинг не удался, идём в обычный TEXT
            ctx.decision.intent = IntentType.TEXT

        # === ПЕРЕХВАТ WEB_SEARCH (поиск через SearXNG) ===
        if ctx.decision.intent == IntentType.WEB_SEARCH:
            if __event_emitter__:
                await __event_emitter__({"type": "status", "data": {"description": "🔍 Ищу в интернете...", "done": False}})
            # tool_context заполнен в _execute_tools
            system_prompt = self._build_system_prompt(ctx)
            messages_for_llm = self._assemble_messages(system_prompt, request.messages, ctx.tool_context)
            target_model = _settings.model_general
            if __event_emitter__:
                await __event_emitter__({"type": "status", "data": {"description": "✅ Результаты найдены, формирую ответ...", "done": True}})
            async for chunk in self._client.chat_stream(
                messages=messages_for_llm,
                model=target_model,
                intent=ctx.decision.intent,
            ):
                yield chunk
            return

        # === ПЕРЕХВАТ ГЕНЕРАЦИИ ИЗОБРАЖЕНИЙ ===
        if ctx.decision.intent == IntentType.DEEP_RESEARCH:
            if __event_emitter__:
                await __event_emitter__({"type": "status", "data": {"description": "🧠 Провожу deep research: ищу источники и собираю обзор...", "done": False}})
            system_prompt = self._build_system_prompt(ctx)
            messages_for_llm = self._assemble_messages(system_prompt, request.messages, ctx.tool_context)
            if __event_emitter__:
                await __event_emitter__({"type": "status", "data": {"description": "✅ Источники обработаны, синтезирую выводы...", "done": True}})
            async for chunk in self._client.chat_stream(
                messages=messages_for_llm,
                model=_settings.model_reasoning,
                intent=ctx.decision.intent,
            ):
                yield chunk
            return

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

        # === ПЕРЕХВАТ ПРЕЗЕНТАЦИЙ ===
        if ctx.decision.intent == IntentType.GENERATE_PRESENTATION:
            # Убрали лишний yield, так как статус теперь в статус-баре
            try:
                links = await self._perform_presentation_generation(ctx, __event_emitter__=__event_emitter__)
                
                msg = "✅ **Презентация успешно создана!**\n\n"
                msg += f"[📥 СКАЧАТЬ PPTX]({links['pptx']})"
                if links.get("pdf"):
                    msg += f" | [📥 СКАЧАТЬ PDF]({links['pdf']})"
                
                # Показываем подсказку, если ХОТЯ БЫ ОДИН файл в Base64
                all_results = links.get("_results", [])
                if any(r.get("is_base64") for r in all_results):
                    msg += MultiHostUploader.get_ux_tip({"is_base64": True})
                
                msg += "\n\n---\n*💡 Подсказка: Вы можете попросить сделать презентацию в стиле: dark (темный), minimalism (минимум деталей), future (футуристичный) или colorful (яркий).*"
                
                yield msg
            except Exception as exc:
                logger.error(f"[Orchestrator] Presentation generation failed: {exc}")
                yield f"❌ **Ошибка создания презентации:** {exc}"
            
            # Финальный статус для очистки индикаторов
            if __event_emitter__:
                await __event_emitter__({"type": "status", "data": {"description": "Завершено", "done": True}})
            return # ОСТАНАВЛИВАЕМ СТРИМИНГ ТЕКСТА

        # === ПЕРЕХВАТ ДОКУМЕНТОВ (DOCX/PDF) ===
        if ctx.decision.intent == IntentType.GENERATE_DOCUMENT:
            try:
                links = await self._perform_document_generation(ctx, __event_emitter__=__event_emitter__)
                
                msg = "✅ **Документ успешно создан!**\n\n"
                msg += f"[📥 СКАЧАТЬ DOCX]({links['docx']})"
                if links.get("pdf"):
                    msg += f" | [📥 СКАЧАТЬ PDF]({links['pdf']})"
                
                # Показываем подсказку, если ХОТЯ БЫ ОДИН файл в Base64
                all_results = links.get("_results", [])
                if any(r.get("is_base64") for r in all_results):
                    msg += MultiHostUploader.get_ux_tip({"is_base64": True})
                
                msg += f"\n\n*Шрифт: {links['style']['font']}, Размер: {links['style']['size']}pt*"
                
                yield msg
            except Exception as exc:
                logger.error(f"[Orchestrator] Document generation failed: {exc}")
                yield f"❌ **Ошибка создания документа:** {exc}"
            
            if __event_emitter__:
                await __event_emitter__({"type": "status", "data": {"description": "Завершено", "done": True}})
            return # ОСТАНАВЛИВАЕМ СТРИМИНГ ТЕКСТА

        # 5. Стриминг ответа
        system_prompt = self._build_system_prompt(ctx)
        
        # ОЧИСТКА КОНТЕКСТА: Если это не анализ файлов, убираем тяжелые блоки RAG
        # Специальная чистка для VISION: удаляем "Найден 1 источник" и объединяем блоки
        if request.has_images and request.messages:
            last_m = request.messages[-1]
            if isinstance(last_m.content, list):
                new_content =[]
                merged_text = []
                image_blocks =[]
                
                for block in last_m.content:
                    if isinstance(block, dict):
                        if block.get("type") == "text":
                            # Вырезаем шум RAG, но аккуратно сохраняем текст транскрипции
                            clean_t = re.sub(
                                r"profile\s+.*?\s+Найден \d+\s+источник[^\n]*", 
                                "\n[🎤 ТРАНСКРИПЦИЯ ИЛИ ТЕКСТ ИЗ ФАЙЛА]:\n", 
                                block["text"], 
                                flags=re.DOTALL | re.IGNORECASE
                            ).strip()
                            if clean_t:
                                merged_text.append(clean_t)
                        elif block.get("type") == "image_url":
                            image_blocks.append(block)
                
                # Собираем заново: ОДИН текстовый блок в начале + Изображения в конце
                if merged_text:
                    text_content = "\n\n".join(merged_text)
                    # [SYSTEM RULE]: Handle concurrent image and audio context integration
                    if image_blocks:
                        text_content += "\n\n[SYSTEM RULE]: Пользователь отправил ИЗОБРАЖЕНИЕ и АУДИО (текст выше). Твоя задача — внимательно изучить картинку и ответить на текстовый запрос с учетом того, что изображено на фото!"
                    
                    new_content.append({"type": "text", "text": text_content})
                
                new_content.extend(image_blocks)
                last_m.content = new_content
            
            elif isinstance(last_m.content, str):
                 last_m.content = re.sub(
                     r"profile\s+.*?\s+Найден \d+\s+источник[^\n]*", 
                     "\n[🎤 ТРАНСКРИПЦИЯ ИЛИ ТЕКСТ ИЗ ФАЙЛА]:\n", 
                     last_m.content, 
                     flags=re.DOTALL | re.IGNORECASE
                 ).strip()

        history = request.get_sanitized_messages(ctx.decision.intent)
        messages_for_llm = self._assemble_messages(system_prompt, history, ctx.tool_context)

        # Выбор модели для стриминга (восстановлено: всегда используем Vision для картинок)
        target_model = _settings.model_vision if request.has_images else _settings.model_general
        
        # ЛОГИРОВАНИЕ ФИНАЛЬНОГО ПРОМПТА (DEBUG уровень)
        logger.debug(f"--- [LLM PROMPT START] ---")
        logger.debug(f"Model: {target_model}")
        for i, m in enumerate(messages_for_llm):
            logger.debug(f"Message {i} [{m.role}]: {str(m.content)[:500]}...")
        logger.debug(f"--- [LLM PROMPT END] ---")

        full_reply_parts: list[str] = []
        try:
            async for chunk in self._client.chat_stream(
                messages=messages_for_llm,
                model=target_model,
                intent=ctx.decision.intent,
            ):
                full_reply_parts.append(chunk)
                yield chunk
        except Exception as exc:
            logger.warning(f"⚠️ [FALLBACK] Стрим {target_model} сбойнул ({exc}). Переключаюсь на mws-gpt-alpha...")
            if not full_reply_parts:
                async for chunk in self._client.chat_stream(
                    messages=messages_for_llm,
                    model="mws-gpt-alpha",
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
        """Вызов MWS API для генерации картинки. Возвращает URL или data-URI."""
        settings = get_settings()
        base_url = settings.mws_base_url.rstrip("/")
        headers = {
            "Authorization": f"Bearer {settings.mws_api_key}",
            "Content-Type": "application/json",
        }

        # Пробуем url-формат (быстрее), потом b64_json как fallback.
        # Таймаут 30 сек — если API не отвечает дольше, значит эндпоинт недоступен.
        for fmt in ("url", "b64_json"):
            payload = {
                "model": model,
                "prompt": prompt,
                "n": 1,
                "size": "512x512",
                "response_format": fmt,
            }
            async with httpx.AsyncClient(timeout=30.0) as client:
                try:
                    resp = await client.post(
                        f"{base_url}/images/generations", json=payload, headers=headers
                    )
                    if resp.status_code != 200:
                        logger.warning(f"[ImageGen] {fmt} → HTTP {resp.status_code}")
                        continue

                    data = resp.json()
                    item = data.get("data", [{}])[0] if data.get("data") else {}

                    if fmt == "url" and item.get("url"):
                        return item["url"]
                    if fmt == "b64_json" and item.get("b64_json"):
                        return f"data:image/png;base64,{item['b64_json']}"

                    logger.warning(f"[ImageGen] {fmt} → пустой ответ: {data}")
                except httpx.TimeoutException:
                    logger.warning(f"[ImageGen] {fmt} → эндпоинт не отвечает (таймаут 30с)")
                    break  # Если таймаут — дальше ждать бесполезно
                except Exception as e:
                    logger.warning(f"[ImageGen] {fmt} → {repr(e)}")
                    continue

        raise RuntimeError(
            "Сервис генерации изображений сейчас недоступен. "
            "Попробуйте позже или обратитесь к администратору."
        )

    async def _pptx_parse_request(self, ctx: _RequestContext, settings, headers) -> dict:
        logger.info("🧠 Анализирую запрос пользователя...")
        system_prompt = (
            "Ты аналитик запросов. Вытащи из текста 3 параметра: "
            "1. 'topic': Точная тема презентации. "
            "2. 'theme': Выбери один стиль: basic, minimalism, dark, colorful, future. Если не указан — basic. "
            "3. 'slides': Количество слайдов (число). Если не указано — верни 8. "
            "Отвечай ТОЛЬКО строгим JSON. Пример: {\"topic\": \"...\", \"theme\": \"dark\", \"slides\": 10}"
        )
        # Добавляем историю для разрешения аналогий (на ту же тему)
        history_str = ""
        if hasattr(ctx, "history") and ctx.history:
            for m in ctx.history:
                history_str += f"{m.role.value}: {str(m.content)[:300]}\n"
        
        messages = []
        if history_str:
            messages.append({"role": "system", "content": f"HISTORY CONTEXT:\n{history_str}\n\nUse this history to resolve 'this', 'same topic', etc."})
        messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": f"Prompt: {ctx.decision.pure_user_query}"})
        
        payload = {
            "model": "mws-gpt-alpha",
            "messages": messages,
            "response_format": {"type": "json_object"}
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            try:
                resp = await client.post(f"{settings.mws_base_url.rstrip('/')}/chat/completions", headers=headers, json=payload)
                resp.raise_for_status()
                raw_content = resp.json()["choices"][0]["message"]["content"]
                parsed = parse_json_robust(raw_content)
                
                final_topic = parsed.get("topic", ctx.decision.pure_user_query)
                logger.debug(f"[Orchestrator] PPTX Topic Resolved: '{final_topic}'")
                return parsed
            except Exception as e:
                logger.error(f"❌ Ошибка Роутера: {repr(e)}")
                return {"topic": ctx.decision.pure_user_query, "theme": "basic", "slides": 8}

    async def _doc_parse_request(self, ctx: _RequestContext, settings, headers) -> dict:
        logger.info("🧠 Анализирую параметры документа...")
        system_prompt = (
            "Ты аналитик документов. Вытащи из текста 3 параметра:\n"
            "1. 'topic': О чем должен быть документ (тема).\n"
            "2. 'font': Название шрифта (например, 'Arial', 'Times New Roman', 'Courier New'). Если не указан — верни 'Times New Roman'.\n"
            "3. 'size': Размер шрифта (число). Если не указан — верни 14.\n"
            "Отвечай ТОЛЬКО строгим JSON. Пример: {\"topic\": \"...\", \"font\": \"Arial\", \"size\": 12}"
        )
        # Добавляем историю для разрешения аналогий (на ту же тему)
        history_str = ""
        if hasattr(ctx, "history") and ctx.history:
            for m in ctx.history:
                history_str += f"{m.role.value}: {str(m.content)[:300]}\n"
                
        messages = []
        if history_str:
            messages.append({"role": "system", "content": f"HISTORY CONTEXT:\n{history_str}\n\nUse this history to resolve 'this', 'same topic', etc."})
        messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": f"Prompt: {ctx.decision.pure_user_query}"})
        
        payload = {
            "model": "mws-gpt-alpha",
            "messages": messages,
            "response_format": {"type": "json_object"}
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            try:
                resp = await client.post(f"{settings.mws_base_url.rstrip('/')}/chat/completions", headers=headers, json=payload)
                resp.raise_for_status()
                raw_content = resp.json()["choices"][0]["message"]["content"]
                parsed = parse_json_robust(raw_content)
                
                final_topic = parsed.get("topic", ctx.decision.pure_user_query)
                logger.debug(f"[Orchestrator] DOC Topic Resolved: '{final_topic}'")
                return parsed or {"topic": ctx.decision.pure_user_query, "font": "Times New Roman", "size": 14}
            except Exception as e:
                logger.error(f"❌ Ошибка парсинга документа: {repr(e)}")
                return {"topic": ctx.decision.pure_user_query, "font": "Times New Roman", "size": 14}

    async def _pptx_get_skeleton(self, topic: str, slide_count: int, settings, headers) -> dict:
        logger.info(f"🦴 Создаю структуру на {slide_count} слайдов...")
        system_prompt = (
            f"Ты архитектор презентаций. Создай структуру на тему '{topic}'. "
            f"АБСОЛЮТНО КРИТИЧНО: Сделай ровно {slide_count} слайдов (включая заглавный и финальный)! "
            "Верни ТОЛЬКО типы и заголовки. Поля content НЕ НУЖНЫ. "
            "Чередуй макеты: 'text', 'columns', 'image'. Первый всегда 'title', последний должен быть логическим завершением темы. "
            f"Всего должно быть ровно {slide_count} элементов в массиве 'slides'. "
            "НИКОГДА НЕ ОСТАВЛЯЙ 'title' ПУСТЫМ! "
            "Отвечай ТОЛЬКО строгим JSON: {\"slides\": [{\"type\": \"...\", \"title\": \"...\"}, ...]}"
        )
        payload = {
            "model": "mws-gpt-alpha",
            "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": "Сделай структуру."}],
            "response_format": {"type": "json_object"}
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            try:
                resp = await client.post(f"{settings.mws_base_url.rstrip('/')}/chat/completions", headers=headers, json=payload)
                resp.raise_for_status()
                raw_content = resp.json()["choices"][0]["message"]["content"]
                logger.debug(f"[Orchestrator] Raw skeleton: {raw_content}")
                parsed = parse_json_robust(raw_content)
                if not parsed or not isinstance(parsed, dict):
                    raise ValueError("Failed to parse skeleton JSON")
                return parsed
            except Exception as e:
                logger.error(f"❌ Ошибка Скелета: {e}")
                return None

    async def _pptx_get_slide_content(self, topic: str, s_type: str, title: str, settings, headers) -> dict:
        if s_type in ["title", "section"]:
            return {"content": ""}

        system_prompt = (
            f"Ты копирайтер. Тема презентации: '{topic}'. "
            f"Сейчас ты пишешь контент ТОЛЬКО для одного слайда. Тип: '{s_type}', Заголовок: '{title}'. "
            "Правила ответа: "
            "- Если тип 'text': верни {\"content\": \"Глубокий абзац текста на 3-4 предложения\"}. "
            "- Если тип 'columns': верни {\"content\": [{\"sub\": \"Заголовок 1\", \"txt\": \"Текст 1\"}, {\"sub\": \"Заголовок 2\", \"txt\": \"Текст 2\"}]}. Строго 2 объекта, не так много текста, 2 предложения максимум "
            "- Если тип 'image': верни {\"content\": \"ОДИН  АБЗАЦ (максимум 3 предложения, самая суть). Не пиши много, чтобы текст не пулетел за слайд!\", \"image_query\": \"запрос для картинки на английском (2-3 слова)\"}. "
            "Отвечай ТОЛЬКО строгим JSON."
        )
        payload = {
            "model": "mws-gpt-alpha",
            "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": "Напиши контент."}],
            "response_format": {"type": "json_object"}
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            try:
                resp = await client.post(f"{settings.mws_base_url.rstrip('/')}/chat/completions", headers=headers, json=payload)
                resp.raise_for_status()
                raw_content = resp.json()["choices"][0]["message"]["content"]
                logger.debug(f"[Orchestrator] Raw slide content ({title}): {raw_content}")
                parsed = parse_json_robust(raw_content)
                if not parsed or not isinstance(parsed, dict):
                    raise ValueError("Failed to parse slide content JSON")
                return parsed
            except Exception as e:
                logger.error(f"❌ Ошибка Контента: {e}")
                return {"content": "Ошибка генерации контента"}

    async def _pptx_get_image(self, query: str, settings, headers) -> Optional[BytesIO]:
        logger.info(f"🎨 Рисую: {query}...")
        payload = {
            "model": settings.model_image_gen, 
            "prompt": f"Clean 3d illustration, minimal corporate style, plain background, NO TEXT: {query}", 
            "n": 1
        }
        async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
            try:
                resp = await client.post(f"{settings.mws_base_url.rstrip('/')}/images/generations", headers=headers, json=payload)
                if resp.status_code != 200:
                    logger.error(f"❌ Ошибка API ({resp.status_code}) для запроса '{query}': {resp.text}")
                    return None
                    
                data = resp.json()
                img_item = data.get("data", [{}])[0]
                if img_item.get("b64_json"): 
                    return BytesIO(base64.b64decode(img_item["b64_json"]))
                elif img_item.get("url"): 
                    return BytesIO((await client.get(img_item["url"])).content)
                else:
                    logger.warning(f"⚠️ API не вернул данные картинки для запроса '{query}': {data}")
                    return None
            except Exception as e:
                logger.error(f"❌ Критическая ошибка при загрузке картинки для '{query}': {repr(e)}")
                # Добавляем лог с трейсбеком для глубокой отладки
                logger.opt(exception=True).debug("Детали ошибки картинки:")
                return None

        if (
            ctx.decision.intent == IntentType.DEEP_RESEARCH
            or "deep_research" in ctx.decision.requires_tools
        ):
            query = search_query or ctx.decision.pure_user_query
            logger.info(f"[Orchestrator] DEEP_RESEARCH → '{query}'")
            ctx.tool_context = await self._run_deep_research(query)
            ctx.tools_used.extend(["deep_research", "web_search", "web_parse"])
            return

    @staticmethod
    def _convert_windows_sync(input_path: str, output_path: str):
        """Синхронная конвертация через PowerPoint COM API для Windows."""
        import comtypes.client
        # Инициализация COM для фонового потока
        comtypes.CoInitialize() 
        powerpoint = None
        try:
            powerpoint = comtypes.client.CreateObject("Powerpoint.Application")
            # Открываем презентацию без окна
            presentation = powerpoint.Presentations.Open(input_path, WithWindow=False)
            # 32 - это формат PDF
            presentation.SaveAs(output_path, 32)
            presentation.Close()
            return output_path
        finally:
            if powerpoint:
                powerpoint.Quit()
            comtypes.CoUninitialize()

    async def _convert_pptx_to_pdf(self, input_path: str) -> Optional[str]:
        """Асинхронный оркестратор конвертации (Windows/Linux)."""
        input_path = os.path.abspath(input_path)
        output_path = input_path.replace(".pptx", ".pdf")
        
        if platform.system() == "Windows":
            logger.info("🖥️ Windows detected. Using comtypes/PowerPoint in background thread...")
            try:
                return await asyncio.to_thread(self._convert_windows_sync, input_path, output_path)
            except Exception as e:
                logger.error(f"❌ Windows conversion failed: {e}")
                return None
        else:
            logger.info("🐧 Linux/Docker detected. Using LibreOffice asynchronously...")
            try:
                process = await asyncio.create_subprocess_exec(
                    'libreoffice', '--headless', '--convert-to', 'pdf', 
                    input_path, '--outdir', os.path.dirname(input_path),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE
                )
                stdout, stderr = await process.communicate()
                if process.returncode == 0:
                    return output_path
                else:
                    logger.error(f"❌ Linux conversion failed: {stderr.decode()}")
                    return None
            except Exception as e:
                logger.error(f"❌ Linux conversion failed: {e}")
                return None

    @staticmethod
    def _convert_docx_windows_sync(input_path: str, output_path: str):
        """Синхронная конвертация через Word COM API для Windows."""
        import comtypes.client
        comtypes.CoInitialize() 
        word = None
        try:
            word = comtypes.client.CreateObject("Word.Application")
            # Открываем документ (Visible=False не всегда работает у Word, поэтому просто не показываем)
            doc = word.Documents.Open(input_path, Visible=False)
            # 17 - это константа wdFormatPDF в Word API
            doc.SaveAs(output_path, FileFormat=17)
            doc.Close()
            return output_path
        except Exception as e:
            logger.error(f"Ошибка Word COM: {e}")
            return None
        finally:
            if word:
                word.Quit()
            comtypes.CoUninitialize()

    async def _convert_docx_to_pdf(self, input_path: str) -> Optional[str]:
        """Асинхронный метод конвертации DOCX -> PDF (Windows/Linux)."""
        input_path = os.path.abspath(input_path)
        output_path = input_path.replace(".docx", ".pdf")
        
        if platform.system() == "Windows":
            logger.info("🖥️ Windows detected. Using Word COM for DOCX to PDF...")
            return await asyncio.to_thread(self._convert_docx_windows_sync, input_path, output_path)
        else:
            logger.info("🐧 Linux detected. Using LibreOffice for DOCX to PDF...")
            try:
                # Команда АБСОЛЮТНО ТАКАЯ ЖЕ, как для презентаций! LibreOffice всеяден.
                process = await asyncio.create_subprocess_exec(
                    'libreoffice', '--headless', '--convert-to', 'pdf', 
                    input_path, '--outdir', os.path.dirname(input_path),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE
                )
                stdout, stderr = await process.communicate()
                if process.returncode == 0:
                    return output_path
                else:
                    logger.error(f"❌ Linux DOCX conversion failed: {stderr.decode()}")
                    return None
            except Exception as e:
                logger.error(f"❌ Linux DOCX conversion failed: {e}")
                return None

    async def _perform_presentation_generation(self, ctx: _RequestContext, __event_emitter__=None) -> Dict[str, str]:
        """Спрашивает LLM структуру в JSON и генерирует PPTX файл."""
        if Presentation is None:
            raise ImportError("Library 'python-pptx' is not installed. Please run '.venv\\Scripts\\pip install python-pptx'")
            
        from src.config import get_settings
        import os
        from pptx.util import Inches
        
        settings = get_settings()
        headers = {
            "Authorization": f"Bearer {settings.mws_api_key}",
            "Content-Type": "application/json"
        }

        # Вспомогательная функция для обновления статуса в OpenWebUI
        async def update_status(msg: str, done: bool = False):
            if __event_emitter__:
                await __event_emitter__({
                    "type": "status",
                    "data": {"description": msg, "done": done}
                })

        # 1. АНАЛИЗ ЗАПРОСА
        await update_status("🧠 Анализирую запрос пользователя...")
        parsed_req = await self._pptx_parse_request(ctx, settings, headers)
        topic = parsed_req.get("topic", ctx.decision.pure_user_query)
        theme = parsed_req.get("theme", "basic")
        slide_count = parsed_req.get("slides", 8)
        
        # 2. СКЕЛЕТ
        await update_status(f"🦴 Создаю структуру на {slide_count} слайдов...")
        skeleton = await self._pptx_get_skeleton(topic, slide_count, settings, headers)
        if not skeleton:
            raise ValueError("Не удалось создать структуру презентации")

        # 3. ПОДГОТОВКА ШАБЛОНА
        template_path = os.path.join("templates", f"{theme}.pptx")
        if not os.path.exists(template_path):
            template_path = "templates/basic.pptx"
        
        prs = Presentation(template_path)
        # Очистка шаблона от старых слайдов
        xml_slides = prs.slides._sldIdLst
        for sld in list(xml_slides):
            prs.part.drop_rel(sld.rId)
            xml_slides.remove(sld)

        # 4. НАПОЛНЕНИЕ (Цикл по каждому слайду)
        # Умный лимит: если слайдов больше чем просили, сохраняем структуру (начало + финальный слайд)
        slides_data = skeleton.get("slides", [])
        if len(slides_data) > slide_count and slide_count > 1:
            slides_data = slides_data[:slide_count-1] + [slides_data[-1]]
        
        total = len(slides_data)
        
        for idx, slide_info in enumerate(slides_data):
            s_type = slide_info.get("type", "text")
            title = slide_info.get("title", f"Слайд {idx+1}")
            if not str(title).strip() and s_type != "section": 
                title = f"Слайд {idx+1}"

            await update_status(f"✍️ [{idx+1}/{total}] Пишу контент: {title}...")
            
            slide_content_data = await self._pptx_get_slide_content(topic, s_type, title, settings, headers)
            content = slide_content_data.get("content", "")
            
            try:
                l_idx = {"title": 0, "text": 1, "columns": 2, "image": 3, "section": 4}.get(s_type, 1)
                if l_idx >= len(prs.slide_layouts): l_idx = 1
                slide = prs.slides.add_slide(prs.slide_layouts[l_idx])
                
                # Поиск заголовка
                title_shape = slide.shapes.title
                if not title_shape:
                    txt_shapes = [s for s in slide.shapes if s.has_text_frame]
                    if txt_shapes: title_shape = min(txt_shapes, key=lambda s: s.top)
                if title_shape:
                    title_shape.text = str(title)

                # Логика для колонок
                if s_type == "columns" and isinstance(content, list):
                    boxes = [s for s in slide.shapes if s.has_text_frame and s != title_shape]
                    boxes.sort(key=lambda s: (round(s.top / 100000), s.left))
                    if len(boxes) >= 4 and len(content) == 2:
                        boxes[0].text = str(content[0].get("sub", ""))
                        boxes[2].text = str(content[0].get("txt", ""))
                        boxes[1].text = str(content[1].get("sub", ""))
                        boxes[3].text = str(content[1].get("txt", ""))
                    else:
                        for i, item in enumerate(content[:len(boxes)]):
                            boxes[i].text = str(item.get("sub", "")) + "\n" + str(item.get("txt", ""))

                # Логика для картинки
                elif s_type == "image":
                    txt = "\n".join(content) if isinstance(content, list) else str(content)
                    try: slide.placeholders[1].text = txt
                    except KeyError:
                        boxes = [s for s in slide.shapes if s.has_text_frame and s != title_shape]
                        if boxes: max(boxes, key=lambda s: s.width * s.height).text = txt
                        
                    img_query = slide_content_data.get("image_query", title)
                    # КРИТИЧЕСКОЕ ИСПРАВЛЕНИЕ: Ошибка в картинке теперь не убивает генерацию
                    try:
                        img_stream = await self._pptx_get_image(img_query, settings, headers)
                        if img_stream:
                            pic_ph = next((p for p in slide.placeholders if p.placeholder_format.type in [18, 7]), None)
                            if pic_ph: pic_ph.insert_picture(img_stream)
                            else: slide.shapes.add_picture(img_stream, Inches(5.2), Inches(1.8), width=Inches(4.3))
                    except Exception as img_exc:
                        logger.error(f"⚠️ Не удалось вставить картинку на слайд {idx+1}: {img_exc}")

                # Логика для обычного текста
                else:
                    if s_type not in ["title", "section"]:
                        txt = "\n".join(content) if isinstance(content, list) else str(content)
                        try: slide.placeholders[1].text = txt
                        except KeyError:
                            boxes = [s for s in slide.shapes if s.has_text_frame and s != title_shape]
                            if boxes: max(boxes, key=lambda s: s.width * s.height).text = txt
                            
            except Exception as e:
                logger.error(f"Ошибка слайда {idx+1}: {e}")

        # 5. ПОДГОТОВКА ФАЙЛОВ И КОНВЕРТАЦИЯ
        await update_status("📄 Сохраняю и подготавливаю PDF...")
        
        links = {"pptx": "", "pdf": ""}
        
        with tempfile.TemporaryDirectory() as tmp_dir:
            pptx_path = os.path.join(tmp_dir, "presentation.pptx")
            prs.save(pptx_path)
            
            # Конвертируем в PDF (опционально)
            pdf_path = None
            try:
                pdf_path = await self._convert_pptx_to_pdf(pptx_path)
            except Exception as e:
                logger.warning(f"⚠️ PDF conversion skipped or failed: {e}")

            await update_status("☁️ Загружаю файлы...")
            
            # Загружаем PPTX
            res_pptx = await MultiHostUploader.upload(pptx_path, "application/vnd.openxmlformats-officedocument.presentationml.presentation")
            links["pptx"] = res_pptx["url"]
            upload_results = [res_pptx]

            # Загружаем PDF
            if pdf_path and os.path.exists(pdf_path):
                res_pdf = await MultiHostUploader.upload(pdf_path, "application/pdf")
                links["pdf"] = res_pdf["url"]
                upload_results.append(res_pdf)
            
            links["_results"] = upload_results

            # Если облако недоступно для обоих, делаем fallback на Base64 для PPTX
            if not links["pptx"]:
                with open(pptx_path, "rb") as f:
                    b64 = base64.b64encode(f.read()).decode()
                    links["pptx"] = f"data:application/vnd.openxmlformats-officedocument.presentationml.presentation;base64,{b64}"

        await update_status("✅ Презентация полностью готова! (Совет: используйте 'Дизайн' в PowerPoint для улучшения оформления)", done=True)
        return links

    async def _doc_generate_plan(self, topic: str, settings, headers: dict) -> dict:
        """Генерирует структуру документа (от 4 до 5 разделов) в формате JSON."""
        sys_msg = (
            "Ты — главный редактор. Составь гармоничный и логичный план отчета.\n"
            "ВЕРНИ ТОЛЬКО JSON: {\"title\": \"Название\", \"sections\": [\"Р1\", \"Р2\", ...], \"conclusion\": \"Название заключения\"}.\n"
            "Сделай строго от 4 до 5 разделов. Используй цифры (1. 2.) для оглавления в ответе."
        )
        payload = {
            "model": settings.model_general,
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": f"Составь план документа на тему: {topic}"}
            ],
            "temperature": 0.3
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(f"{settings.mws_base_url.rstrip('/')}/chat/completions", headers=headers, json=payload)
            resp.raise_for_status()
            raw = resp.json()["choices"][0]["message"]["content"]
            plan = parse_json_robust(raw)
            if not plan or "sections" not in plan:
                return {"title": topic, "sections": ["Введение", "Основная часть", "Аналитика"], "conclusion": "Заключение"}
            return plan

    async def _doc_generate_section(self, topic: str, section_title: str, plan_titles: list, settings, headers: dict) -> str:
        """Генерирует богатый форматированием контент раздела."""
        sys_msg = (
            "Ты — мастер технической документации. Напиши раздел документа.\n"
            "ТРЕБОВАНИЯ К ОФОРМЛЕНИЮ:\n"
            "1. В ТЕЛЕ РАЗДЕЛА ЗАПРЕЩЕНО использовать цифры (1. 2.).\n"
            "2. Используй РАЗНООБРАЗНЫЕ маркеры для списков: чередуй точки (•) и тире (-).\n"
            "3. Используй таблицы (|...|), жирный текст (**) и курсив (*).\n"
            "4. Пиши содержательно, до 400 слов.\n"
            "5. ЗАПРЕЩЕНО писать название раздела в начале ответа."
        )
        context = f"Тема: {topic}. Раздел: {section_title}."
        payload = {
            "model": settings.model_general,
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": context}
            ],
            "temperature": 0.7,
            "max_tokens": 1000
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(f"{settings.mws_base_url.rstrip('/')}/chat/completions", headers=headers, json=payload)
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"]

    async def _doc_generate_conclusion(self, topic: str, title: str, settings, headers: dict) -> str:
        """Генерирует заключение и список источников с нумерацией."""
        sys_msg = (
            "Напиши заключение и полный список источников.\n"
            "ВАЖНО: Для списка источников используй НУМЕРОВАННЫЙ СПИСОК (1. 2. 3.).\n"
            "ПИШИ ДО КОНЦА, НЕ ОБРЫВАЙ СПИСОК. Минимум 5-7 источников."
        )
        payload = {
            "model": settings.model_general,
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": f"Тема: {topic}. Заключение: {title}."}
            ],
            "temperature": 0.5,
            "max_tokens": 4000
        }
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(f"{settings.mws_base_url.rstrip('/')}/chat/completions", headers=headers, json=payload)
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"]

    async def _perform_document_generation(self, ctx: _RequestContext, __event_emitter__=None) -> Dict[str, Any]:
        """Генерирует DOCX и PDF итеративно по главам."""
        from src.utils.document_generator import DocumentGenerator
        from src.config import get_settings
        
        settings = get_settings()
        headers = {
            "Authorization": f"Bearer {settings.mws_api_key}",
            "Content-Type": "application/json"
        }

        async def update_status(msg: str, done: bool = False):
            if __event_emitter__:
                await __event_emitter__({"type": "status", "data": {"description": msg, "done": True if done else False}})

        # 1. ПАРАМЕТРЫ И СТРУКТУРА
        await update_status("🎨 Выбираю стиль и проектирую структуру...")
        params = await self._doc_parse_request(ctx, settings, headers)
        topic = params.get("topic", ctx.decision.pure_user_query)
        font_name = params.get("font", "Times New Roman")
        font_size = int(params.get("size", 14))
        
        plan = await self._doc_generate_plan(topic, settings, headers)
        sections = plan.get("sections", [])
        
        full_markdown = f"# {plan.get('title', topic)}\n\n"
        
        # Оглавление (с нумерацией)
        full_markdown += "## Оглавление\n"
        for i, s in enumerate(sections):
            clean_s = re.sub(r'^[-•*\d\.\s]+', '', s)
            full_markdown += f"{i+1}. {clean_s}\n"
        
        c_title = re.sub(r'^[-•*\d\.\s]+', '', plan.get('conclusion', 'Заключение'))
        full_markdown += f"{len(sections)+1}. {c_title}\n\n"

        # 2. Итеративная генерация глав
        for idx, section_title in enumerate(sections):
            status_msg = f"✍️ Пишу раздел {idx+1}/{len(sections)}: {section_title}..."
            await update_status(status_msg)
            
            clean_title = re.sub(r'^[-•*\d\.\s]+', '', section_title)
            content = await self._doc_generate_section(topic, clean_title, sections, settings, headers)
            
            # РАДИКАЛЬНОЕ УДАЛЕНИЕ ДУБЛЕЙ ЗАГОЛОВКОВ
            content_lines = content.strip().split('\n')
            if content_lines and content_lines[0].strip().startswith('#'):
                # Если первая строка - заголовок и он похож на название раздела, удаляем его
                first_line = content_lines[0].strip().lower()
                title_lower = clean_title.lower()
                if title_lower in first_line or first_line.strip('# ').strip() == title_lower:
                    content = '\n'.join(content_lines[1:]).strip()

            full_markdown += f"## {idx+1}. {clean_title}\n\n{content}\n\n"

        # 3. Заключение
        await update_status("🏁 Оформляю выводы и источники...")
        conclusion = await self._doc_generate_conclusion(topic, plan.get("conclusion", "Заключение"), settings, headers)
        full_markdown += f"## {len(sections)+1}. {c_title}\n\n{conclusion}\n\n"

        # 4. Сборка файлов
        await update_status("📄 Собираю финальный документ...")

        links = {"docx": "", "pdf": "", "style": {"font": font_name, "size": font_size}}
        
        with tempfile.TemporaryDirectory() as tmp_dir:
            docx_path = os.path.join(tmp_dir, "document.docx")
            await DocumentGenerator.create_docx_from_markdown(full_markdown, docx_path, font_name=font_name, font_size=font_size)
            
            # Конвертируем в PDF (опционально)
            pdf_path = None
            try:
                pdf_path = await self._convert_docx_to_pdf(docx_path)
            except Exception as e:
                logger.warning(f"⚠️ DOCX to PDF conversion skipped or failed: {e}")

            await update_status("☁️ Загружаю файлы...")
            
            # Загрузка DOCX
            res_docx = await MultiHostUploader.upload(docx_path, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
            links["docx"] = res_docx["url"]
            upload_results = [res_docx]

            # Загрузка PDF
            if pdf_path and os.path.exists(pdf_path):
                res_pdf = await MultiHostUploader.upload(pdf_path, "application/pdf")
                links["pdf"] = res_pdf["url"]
                upload_results.append(res_pdf)
            
            links["_results"] = upload_results
            
            if not links["docx"]:
                with open(docx_path, "rb") as f:
                    b64 = base64.b64encode(f.read()).decode()
                    links["docx"] = f"data:application/vnd.openxmlformats-officedocument.wordprocessingml.document;base64,{b64}"

        await update_status("✅ Документ готов!", done=True)
        return links

    # ── Приватные методы: этапы пайплайна ─────────────────────

    @staticmethod
    def _extract_all_rag_files(message_text: str) -> list:
        """Извлекает все имена файлов из RAG [source N] блоков в сообщении пользователя."""
        pattern = r'\[source \d+\]\s*\n([^\n]+\.(?:pdf|csv|txt|docx|xlsx|pptx|json|md))'
        matches = re.findall(pattern, message_text, re.IGNORECASE)
        return [m.strip() for m in matches]

    @staticmethod
    def _extract_target_file(message_text: str, all_rag_files: list) -> str:
        """Определяет файл, о котором спрашивает пользователь, на основе текста вопроса."""
        if not all_rag_files:
            return ""
        if len(all_rag_files) == 1:
            return all_rag_files[0]

        # Вопрос пользователя — текст ДО блока ### Context
        parts = message_text.split("### Context")
        user_question = parts[0].strip() if len(parts) > 1 else message_text
        q_lower = user_question.lower()

        # 1. Явное упоминание имени файла (в т.ч. @filename)
        for fname in all_rag_files:
            if fname.lower() in q_lower:
                return fname

        # 2. Ключевые слова по расширению
        if any(w in q_lower for w in ["pdf", "документ", "отчёт", "отчет", "report", "contract", "договор"]):
            for f in all_rag_files:
                if f.lower().endswith(".pdf"):
                    return f
        if any(w in q_lower for w in ["csv", "таблиц", "данны", "excel", "xlsx", "spreadsheet", "строк", "колонк"]):
            for f in all_rag_files:
                if f.lower().endswith((".csv", ".xlsx")):
                    return f

        # 3. По умолчанию — последний файл (самый недавно загруженный)
        return all_rag_files[-1]

    async def _prepare_context(self, request: ChatRequest) -> _RequestContext:
        """
        Выполняет поиск в памяти, роутинг и запуск инструментов.
        """
        t_start = time.monotonic()
        user_message = request.last_user_message
        current_date_str = datetime.datetime.now().strftime("%A, %d %B %Y %H:%M")

        # DEBUG: логируем первые 600 символов сообщения если есть файлы
        if request.has_files:
            logger.info(f"[RAG-DEBUG] has_files=True, message preview:\n{user_message[:600]!r}")

        # Шаг 2: Поиск в долгосрочной памяти
        memory_ctx = await self._injector.get_memory_context(
            user_id=request.user_id,
            query_text=user_message,
        )
        logger.debug(f"[Orchestrator] Память извлечена за {(time.monotonic() - t_start)*1000:.0f}ms")

        # Собираем информацию о вложениях для роутера (на основе ВСЕЙ истории)
        attachments_info = []
        if request.has_images: attachments_info.append("IMAGES")
        if request.has_files: attachments_info.append("DOCUMENTS/PDF/TEXT")
        if request.has_audio: attachments_info.append("AUDIO_TRANSCRIPTION")

        # Шаг 3: Классификация интента (роутинг)
        # Оптимизация: передаем Роутеру только последние 5 сообщений для скорости
        router_history = request.messages[:-1][-5:] if len(request.messages) > 1 else []
        
        t_router = time.monotonic()
        decision = await self._router.classify(
            user_message=user_message,
            conversation_context=router_history,
            current_date_str=current_date_str,
            attachments_info=attachments_info,
        )
        logger.info(f"[Orchestrator] Роутер: {decision.intent} ({decision.confidence*100:.0f}%) за {(time.monotonic() - t_router)*1000:.0f}ms")

        # Vision Lock: если есть картинки и роутер не нашел специфичного интента, 
        # принудительно включаем режим анализа изображений
        if request.has_images and decision.intent == IntentType.TEXT:
            decision.intent = IntentType.IMAGE

        # Шаг 4: Выполнение инструментов
        if request.metadata.get("deep_research_mode"):
            decision.intent = IntentType.DEEP_RESEARCH
            if "deep_research" not in decision.requires_tools:
                decision.requires_tools.append("deep_research")

        ctx = _RequestContext(
            memory_ctx=memory_ctx,
            decision=decision,
            current_date_str=current_date_str,
            history=router_history, # Сохраняем историю для разрешения ссылок "на ту же тему"
        )
        await self._execute_tools(ctx, decision.pure_user_query or user_message)

        # Определяем файлы из RAG-контекста (если есть)
        ctx.all_rag_files = WorkspaceOrchestrator._extract_all_rag_files(user_message)
        ctx.target_file = WorkspaceOrchestrator._extract_target_file(user_message, ctx.all_rag_files)
        if ctx.target_file:
            logger.info(f"[Orchestrator] RAG target file: '{ctx.target_file}', all RAG files: {ctx.all_rag_files}")

        return ctx

    async def _execute_tools(self, ctx: _RequestContext, search_query: str) -> None:
        """
        Запуск инструментов на основе решения роутера.
        """
        from src.tools.web_search import search_web
        from src.tools.web_parse import parse_url, extract_first_url

        # ── WEB_PARSE: парсинг страницы по URL ───────────────
        if ctx.decision.intent == IntentType.WEB_PARSE:
            url = extract_first_url(search_query)
            if url:
                logger.info(f"[Orchestrator] WEB_PARSE → {url}")
                result = await parse_url(url)
                ctx.tool_context = result
                ctx.tools_used.append("web_parse")
            else:
                logger.warning("[Orchestrator] WEB_PARSE: URL не найден в запросе")
                ctx.decision.intent = IntentType.TEXT
            return

        # ── WEB_SEARCH: поиск через SearXNG ──────────────────
        if ctx.decision.intent == IntentType.WEB_SEARCH:
            # Используем оригинальный запрос пользователя (не переведённый LLM-роутером),
            # чтобы поиск шёл на языке пользователя (русский → русские результаты)
            query = search_query or ctx.decision.pure_user_query
            logger.info(f"[Orchestrator] WEB_SEARCH → '{query}'")
            result = await search_web(
                query=query,
                searxng_base_url=_settings.searxng_base_url,
            )
            ctx.tool_context = result
            ctx.tools_used.append("web_search")
            return

        if "deep_research" in ctx.decision.requires_tools:
            logger.info("[Orchestrator] Запрошено глубокое исследование (не реализовано)")

    # ── Приватные помощники ──────────────────────────────────

        if (
            ctx.decision.intent == IntentType.DEEP_RESEARCH
            or "deep_research" in ctx.decision.requires_tools
        ):
            query = search_query or ctx.decision.pure_user_query
            logger.info(f"[Orchestrator] DEEP_RESEARCH → '{query}'")
            ctx.tool_context = await self._run_deep_research(query)
            ctx.tools_used.extend(["deep_research", "web_search", "web_parse"])
            return

    async def _run_deep_research(self, query: str) -> str:
        """
        Multi-step research flow:
        1. Run several focused web searches.
        2. Extract top URLs from those results.
        3. Parse a few best pages.
        4. Return a compact research bundle for the final synthesis model.
        """
        from src.tools.web_parse import extract_urls, parse_url
        from src.tools.web_search import search_web

        search_blocks: list[str] = []
        parsed_blocks: list[str] = []
        seen_urls: set[str] = set()

        for search_variant in self._build_research_queries(query):
            result = await search_web(
                query=search_variant,
                searxng_base_url=_settings.searxng_base_url,
                num_results=5,
            )
            search_blocks.append(f"## Search Query: {search_variant}\n{result}")

            for url in extract_urls(result):
                if len(seen_urls) >= 3:
                    break
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                page_content = await parse_url(url)
                parsed_blocks.append(f"## Parsed Source: {url}\n{page_content}")

            if len(seen_urls) >= 3:
                break

        bundle_parts = [
            f"# Deep Research Bundle\n\nPrimary question: {query}",
            "\n\n".join(search_blocks) if search_blocks else "No search results collected.",
        ]
        if parsed_blocks:
            bundle_parts.append("\n\n".join(parsed_blocks))

        return "\n\n".join(bundle_parts)

    @staticmethod
    def _build_research_queries(query: str) -> list[str]:
        """Generate a few deterministic query variants without asking another model."""
        normalized = (query or "").strip()
        if not normalized:
            return []

        lower = normalized.lower()
        if any("а" <= ch <= "я" or ch == "ё" for ch in lower):
            suffixes = [
                "",
                " обзор источники",
                " сравнение мнения экспертов",
            ]
        else:
            suffixes = [
                "",
                " overview sources",
                " comparison expert analysis",
            ]

        queries: list[str] = []
        for suffix in suffixes:
            candidate = f"{normalized}{suffix}".strip()
            if candidate not in queries:
                queries.append(candidate)
        return queries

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
            if ctx.decision.intent == IntentType.WEB_SEARCH:
                parts.append(
                    "\n\n[WEB SEARCH RESULTS GUIDELINES]\n"
                    "1. Fresh web search results are provided below in the SOURCE DATA block. USE THEM as your PRIMARY source.\n"
                    "2. Extract specific facts, numbers, dates directly from the results — do NOT make up values.\n"
                    "3. If results contain the answer, give it directly and concisely.\n"
                    "4. If results are incomplete, say what you found and supplement carefully.\n"
                    "5. Do NOT say phrases like 'I cannot access the internet' — you have the results already.\n"
                    "6. Always respond in the user's language (Russian if user wrote in Russian)."
                )
            elif ctx.decision.intent == IntentType.DEEP_RESEARCH:
                parts.append(
                    "\n\n[DEEP RESEARCH GUIDELINES]\n"
                    "1. A multi-source research bundle is provided below in the SOURCE DATA block. USE IT as your PRIMARY source.\n"
                    "2. Synthesize the findings across sources instead of repeating each source separately.\n"
                    "3. Highlight agreements, disagreements, caveats, and uncertainty where relevant.\n"
                    "4. Prefer specific dates, numbers, names, and cited sources from the provided data.\n"
                    "5. Structure the answer like a concise research brief, not a casual chat reply.\n"
                    "6. Do NOT say you cannot browse вЂ” the research data is already provided.\n"
                    "7. Always respond in the user's language."
                )
            elif ctx.decision.intent == IntentType.WEB_PARSE:
                parts.append(
                    "\n\n[WEB PAGE CONTENT GUIDELINES]\n"
                    "1. You have been provided with the content of a web page the user shared.\n"
                    "2. Answer the user's question based on this content.\n"
                    "3. If the page content does not answer the question, say so and use your knowledge.\n"
                    "4. Always respond in the user's language."
                )
            else:
                target_note = (
                    f"\nFOCUS FILE: The user is asking about \"{ctx.target_file}\". "
                    "Answer ONLY from the source block that corresponds to this file."
                ) if ctx.target_file else ""
                all_files_note = (
                    f"\nFILES IN CONTEXT: {', '.join(ctx.all_rag_files)}"
                ) if len(ctx.all_rag_files) > 1 else ""
                parts.append(
                    "\n\n[FILE ANALYSIS GUIDELINES]\n"
                    "The user has uploaded one or more files. Their content is injected by the RAG system as [source N] blocks in the context.\n"
                    f"{target_note}{all_files_note}\n"
                    "STRICT RULES:\n"
                    "1. IDENTIFY which source/file the user's question refers to based on file name or content type.\n"
                    "2. Answer ONLY from the relevant source. Do NOT mix data from different files.\n"
                    "3. If the user asks about a PDF — use only PDF source blocks. If about CSV — use only CSV source blocks.\n"
                    "4. If multiple sources exist, mention which file your answer comes from.\n"
                    "5. If the relevant file does not contain the answer, say so explicitly. Do NOT substitute data from another file.\n"
                    "6. Always respond in the user's language."
                )
        elif ctx.decision.intent == IntentType.IMAGE:
            parts.append(
                "\n\n[VISION GUIDELINES]\n"
                "1. You are analyzing an image provided by the user.\n"
                "2. IMPORTANT: If there is a text instruction or audio transcription accompanying the image, PRIORITIZE it above everything else.\n"
                "3. Perform deep analysis (e.g., trends, causes, reasons) as requested. Do NOT just describe the image unless asked for a simple description.\n"
                "4. If the user asks for a chart analysis, look for specific values and labels to justify your answer."
            )
        elif ctx.decision.intent == IntentType.DIAGRAM:
            parts.append(
                "\n\n[DIAGRAM GUIDELINES]\n"
                "1. The user wants a diagram or flowchart. You MUST use Mermaid syntax.\n"
                "2. Wrap the code in a triple-backtick block with the 'mermaid' language identifier.\n"
                "3. CRITICAL: Node IDs MUST be plain Latin letters or numbers only (A, B, C1, nodeX). "
                "NEVER use Cyrillic, spaces, or special characters in node IDs. "
                "Node LABELS (inside quotes) can be in any language including Russian.\n"
                "4. CRITICAL: Always use double quotes for ALL node labels: node_id[\"Текст на русском\"].\n"
                "5. CRITICAL: Edge labels MUST be wrapped in double quotes on BOTH sides: A -->|\"Label\"| B. "
                "Never leave edge label quotes unclosed.\n"
                "6. Example: ```mermaid\ngraph TD\n  A[\"Введение\"] --> B[\"Область исследования\"]\n  B -->|\"Проблема\"| C[\"Цели\"]\n  C --> D[\"Методология\"]\n```\n"
                "7. For `classDiagram`, define enums as classes with the `<<enumeration>>` stereotype.\n"
                "8. For complex diagrams, avoid `(` or `)` in node IDs themselves, use them ONLY inside quoted labels.\n"
                "9. Choose the appropriate Mermaid type (graph TD, sequenceDiagram, classDiagram, etc.) based on the request."
            )
        else:
            parts.append(
                "\n\n[CONTEXT NOTICE]\n"
                "Some document context (RAG) might have been hidden to prioritize your current discussion. "
                "If the user asks about uploaded files, acknowledge that you can see them if requested."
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

        # Внедряем tool_context (например, RAG) только если это уместно для интента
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
