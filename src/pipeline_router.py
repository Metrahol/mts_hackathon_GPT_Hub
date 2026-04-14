"""
src/pipeline_router.py
─────────────────────────────────────────────────────────────
Адаптер Pipe для интеграции с OpenWebUI.

Особенности:
- Полная поддержка истории диалога (без потери контекста).
- Стриминг через асинхронные генераторы.
- Идеальная работа с изображениями (сохраняет оригинальные форматы JPEG/PNG/WEBP).
- Сохраняет текст документов (RAG) без удаления тегов.
"""

import re
import base64
import os
import asyncio
import aiofiles
import logging
import mimetypes
import tempfile
from typing import List, Union, Generator, Iterator, Optional, AsyncIterator, Any

import aiohttp
from pydantic import BaseModel
import sys
from loguru import logger

def _find_project_root() -> str:
    candidates = []
    try:
        candidates.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    except NameError:
        pass
    candidates.append(os.getcwd())
    for c in candidates:
        if os.path.isdir(os.path.join(c, "src")):
            return c
    return candidates[0] if candidates else os.getcwd()

_PROJECT_ROOT = _find_project_root()
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from src.core.mws_client import MWSClient


class Pipe:
    """
    Класс Pipe для OpenWebUI.
    Оборачивает WorkspaceOrchestrator и обеспечивает совместимость с API OpenWebUI.
    """

    class Valves(BaseModel):
        CHAT_MODEL: str = "mws-gpt-alpha"
        VISION_MODEL: str = "cotype-pro-vl-32b"
        REASONING_MODEL: str = "deepseek-r1-distill-qwen-32b"
        IMAGE_GEN_MODEL: str = "qwen-image-lightning"
        AUDIO_MODEL: str = "whisper-medium"

    def __init__(self):
        self.valves = self.Valves()
        self._transcript_cache = {}  # Кэш для транскрипций: {file_hash_or_path: text}
        self.type = "manifold"
        self.id = "mws_router"
        self.name = "‎" # Используем невидимый символ (Left-to-Right Mark), чтобы убрать префикс
        self.valves = self.Valves()
        self._store = None

    def pipes(self):
        """Возвращает список доступных моделей с разделением на категории."""
        # Используем специальный символ '　' (идеографический пробел) для более широкого отступа
        return [
            {"id": "smart-router", "name": "✨ Умный помощник (Авто-выбор)"},
            
            {"id": "header-daily", "name": "［ ━━━━━━━━━━ 🚀 ПОВСЕДНЕВНЫЕ ━━━━━━━━━━ ］"},
            {"id": "llama-3.1-8b-instruct", "name": "　　🚀 llama-3.1-8b"},
            {"id": "mws-gpt-alpha", "name": "　　🚀 mws-gpt-alpha"},
            {"id": "gpt-oss-20b", "name": "　　🚀 gpt-oss-20b"},
            {"id": "T-pro-it-1.0", "name": "　　🚀 T-pro-it-1.0"},
            
            {"id": "header-reasoning", "name": "［ ━━━━━━━━━━ 🧠 РАЗМЫШЛЕНИЯ ━━━━━━━━━━ ］"},
            {"id": "deepseek-r1-distill-qwen-32b", "name": "　　🧠 deepseek-r1-32b"},
            {"id": "QwQ-32B", "name": "　　🧠 QwQ-32B"},
            {"id": "kimi-k2-instruct", "name": "　　🧠 kimi-k2-instruct"},
            {"id": "gemma-3-27b-it", "name": "　　🧠 gemma-3-27b-it"},
            
            {"id": "header-coding", "name": "［ ━━━━━━━━━━ 💻 РАЗРАБОТКА ━━━━━━━━━━ ］"},
            {"id": "qwen3-coder-480b-a35b", "name": "　　💻 qwen3-coder-480b"},
            {"id": "qwen3-32b", "name": "　　💻 qwen3-32b"},
            
            {"id": "header-flagship", "name": "［ ━━━━━━━━━━ 👑 ФЛАГМАНЫ ━━━━━━━━━━ ］"},
            {"id": "qwen2.5-72b-instruct", "name": "　　👑 qwen2.5-72b"},
            {"id": "llama-3.3-70b-instruct", "name": "　　👑 llama-3.3-70b"},
            {"id": "gpt-oss-120b", "name": "　　👑 gpt-oss-120b"},
            {"id": "Qwen3-235B-A22B-Instruct-2507-FP8", "name": "　　👑 Qwen3-235B"},
            {"id": "glm-4.6-357b", "name": "　　👑 glm-4.6-357b"},
        ]

    async def _transcribe_audio(self, url: str, path: str, model: str) -> str:
        """Транскрибирует аудио с использованием кэша по имени файла."""
        # Используем имя файла как ключ кэша (более стабильно чем URL в OpenWebUI)
        cache_key = os.path.basename(path)
        
        if cache_key in self._transcript_cache:
            logger.info(f"[Audio] Использую кэш для файла {cache_key}")
            return self._transcript_cache[cache_key]

        logger.info(f"[Audio] Начинаю новую транскрипцию для {cache_key}")
        client = MWSClient()
        text = await client.transcribe(path, model)
        if text:
            self._transcript_cache[cache_key] = text
        return text

    def _extract_text(self, content: Any) -> str:
        """Извлечение чистого текста из сообщений разных форматов с очисткой шума."""
        if content is None:
            return ""
        
        text = ""
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict):
                    t = item.get("text") or item.get("content")
                    if isinstance(t, str):
                        parts.append(t)
            text = "\n".join(parts)
        else:
            text = str(content)
            
        # Очистка системного шума OpenWebUI и RAG-инъекций
        # 1. Стрип профилей и найденных источников
        text = re.sub(r"(?i)profile\s+.*?\s+Найден \d+ источник.*?(?=\n\n|$)", "", text, flags=re.DOTALL).strip()
        # 2. Стрип общих RAG-блоков типа "Context:\n..." если они не несут смысла
        if "Context:" in text and len(text) < 500:
             text = re.sub(r"(?i)^Context:\s*.*", "", text, flags=re.DOTALL).strip()
        
        return text

    async def _download_attachments(self, messages: List[dict], body_files: Optional[List[dict]] = None) -> dict[str, dict]:
        """Скачивает вложения и возвращает маппинг URL -> информация о файле."""
        out = {}
        unique_urls = []
        
        # 1. Собираем файлы из корня body (часто тут лежат новые загрузки)
        if body_files and isinstance(body_files, list):
            for f in body_files:
                if isinstance(f, dict) and f.get("url"):
                    unique_urls.append((f["url"], f.get("name", "file")))

        # 2. Собираем файлы из истории сообщений
        for m in messages:
            # Массив возможных ключей, где OpenWebUI прячет файлы
            search_sources = [
                m.get("attachments") or [],
                m.get("files") or [],
                m.get("metadata", {}).get("files") or [],
                m.get("metadata", {}).get("documents") or []
            ]
            
            for src in search_sources:
                if not isinstance(src, list): continue
                for a in src:
                    if not isinstance(a, dict): continue
                    url = a.get("url") or a.get("id") # Бывает, что только ID
                    if not url: continue
                    
                    # Если это ID файла без URL, достраиваем его (специфика OpenWebUI)
                    if not url.startswith("http") and not url.startswith("data:"):
                        url = f"/api/v1/files/{url}/content"
                        
                    if url not in [u for u, _ in unique_urls]:
                        unique_urls.append((url, a.get("name", a.get("filename", "file"))))
        
        if not unique_urls:
            return out
            
        async with aiohttp.ClientSession() as session:
            tasks = [self._download_one(session, url, name) for url, name in unique_urls]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for (url, _), r in zip(unique_urls, results):
                if isinstance(r, dict):
                    out[url] = r
        return out

    async def _download_one(self, session: aiohttp.ClientSession, url: str, name: str) -> Optional[dict]:
        """Скачивает один файл по URL."""
        suffix = os.path.splitext(name)[1] or ""
        mime, _ = mimetypes.guess_type(name)
        mime = mime or "application/octet-stream"
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        tmp.close()
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    os.unlink(tmp.name)
                    return None
                async with aiofiles.open(tmp.name, "wb") as f:
                    await f.write(await resp.read())
            return {
                "path": tmp.name,
                "name": name,
                "mime": mime,
                "type": "image" if mime.startswith("image/") else "file",
            }
        except Exception:
            try:
                os.unlink(tmp.name)
            except:
                pass
            return None



    async def pipe(
        self,
        body: dict,
        __user__=None,
        __event_emitter__=None,
        __event_call__=None,
        __files__=None,
    ) -> AsyncIterator[str]:
        from src.core.models import Message, Role, ChatRequest, IntentType
        from src.core.mws_client import MWSClient
        from src.agents.orchestrator import WorkspaceOrchestrator
        from src.storage.chroma_store import ChromaMemoryStore
        from src.config import get_settings

        if getattr(self, "_store", None) is None:
            self._store = ChromaMemoryStore()

        messages = body.get("messages", []) or []
        if not messages:
            yield "Ошибка: сообщения не переданы"
            return

        user_msg = messages[-1]
        user_text = self._extract_text(user_msg.get("content"))

        # ── Быстрый обход системных задач (заголовки, подсказки) ─
        user_text_lower = user_text.lower().strip()
        is_internal_task = (
            user_text_lower.startswith("### task:") or
            "create a concise" in user_text_lower or
            "suggest 3-5 relevant follow-up" in user_text_lower or
            "title generation" in user_text_lower
        )
        if is_internal_task:
            conversation = []
            for raw_m in messages:
                role_str = raw_m.get("role", "")
                if role_str in ("user", "assistant", "system"):
                    conversation.append(Message(role=Role(role_str), content=raw_m.get("content", "")))
            async with MWSClient() as client:
                async for chunk in client.chat_stream(
                    messages=conversation,
                    model=self.valves.CHAT_MODEL,
                    intent=IntentType.TEXT,
                ):
                    yield chunk
            return

        # ── Основной пайплайн ─────────────────────────────────────
        # Пытаемся достать ID пользователя из разных источников OpenWebUI
        user_id = "anonymous"
        if isinstance(__user__, dict) and __user__.get("id"):
            user_id = __user__["id"]
        elif isinstance(body.get("user"), dict) and body["user"].get("id"):
            user_id = body["user"]["id"]
            
        session_id = body.get("session_id", "default")

        try:
            user_msg = messages[-1] if messages else None
            body_files = body.get("files", []) or []
            
            url_to_file = await self._download_attachments(messages, body_files=body_files)
            logger.debug(f"[Router] Attachments discovered: {len(url_to_file)}")
            downloaded_paths = [f["path"] for f in url_to_file.values()]

            conversation: List[Message] = []
            
            for raw_m in messages:
                role_str = raw_m.get("role", "")
                raw_content = raw_m.get("content", "")
                
                if role_str not in ("user", "assistant", "system"):
                    continue

                # === ОЧИЩАЕМ ИСТОРИЮ ОТ ГИГАНТСКИХ BASE64 КАРТИНОК ИЗ ОТВЕТОВ (Экономия токенов) ===
                if role_str == "assistant" and isinstance(raw_content, str):
                    raw_content = re.sub(
                        r'!\[.*?\]\(data:image/[^;]+;base64,[^\)]+\)', 
                        '[Сгенерированное ранее изображение]', 
                        raw_content
                    )

                # === РЕКОНСТРУКЦИЯ СООБЩЕНИЙ С ВЛОЖЕНИЯМИ ===
                if role_str == "user":
                    content_blocks = []
                    
                    # 1. ОБРАБОТКА ПОСЛЕДНЕГО СООБЩЕНИЯ (АГРЕГАТОР)
                    if raw_m is user_msg:
                        # Собираем транскрипции
                        audio_transcripts = []
                        # Собираем все возможные источники файлов для последнего сообщения
                        current_msg_files = (raw_m.get("attachments", []) or []) + (raw_m.get("files", []) or [])
                        # Добавляем файлы из корня body, так как они относятся к текущему запросу
                        all_current_files = current_msg_files + body_files
                        
                        # Убираем дубликаты по URL
                        seen_urls = set()
                        unique_current_files = []
                        for f in all_current_files:
                            if isinstance(f, dict) and f.get("url") and f["url"] not in seen_urls:
                                seen_urls.add(f["url"])
                                unique_current_files.append(f)

                        for a in unique_current_files:
                            url = a.get("url")
                            f = url_to_file.get(url)
                            if not f: continue
                            
                            f_path = f["path"]
                            f_name = f.get("name") or "file"
                            if f.get("mime", "").startswith("audio/") or f_name.lower().endswith((".mp3", ".wav", ".ogg", ".m4a")):
                                # ТРАНСКРИБАЦИЯ
                                yield f"🎧 *Слушаю и расшифровываю '{f_name}'...*\n\n"
                                transcript = await self._transcribe_audio(url, f_path, self.valves.AUDIO_MODEL)
                                
                                if transcript:
                                    audio_transcripts.append(f"[ТРАНСКРИПЦИЯ АУДИО '{f_name}']: {transcript}")
                                else:
                                    audio_transcripts.append(f"[ОШИБКА: Не удалось распознать '{f_name}']")

                        # Собираем основной текст
                        original_text = self._extract_text(raw_content)
                        
                        # Объединяем весь текст в ОДИН блок для нейронки
                        full_text_parts = []
                        if audio_transcripts:
                            full_text_parts.append("\n\n".join(audio_transcripts))
                        if original_text:
                            full_text_parts.append(original_text)
                            
                        # Если вообще нет текста (только картинка), добавляем дефолтную инструкцию, чтобы роутер не галлюцинировал
                        if not full_text_parts:
                            full_text_parts.append("Look at the attachments and analyze them.")

                        content_blocks.append({"type": "text", "text": "\n\n".join(full_text_parts)})

                        # Собираем КАРТИНКИ
                        # Из контента
                        if isinstance(raw_content, list):
                            for item in raw_content:
                                if isinstance(item, dict) and item.get("type") in ("image_url", "image"):
                                    content_blocks.append(item)
                        
                        # Из вложений (если еще не добавлены)
                        for a in unique_current_files:
                            url = a.get("url")
                            # Проверяем, нет ли уже этой картинки в блоках (по URL или по совпадению)
                            if any(isinstance(b, dict) and b.get("image_url", {}).get("url") == url for b in content_blocks):
                                continue
                            f = url_to_file.get(url)
                            if f and f.get("mime", "").startswith("image/"):
                                # logger.info(f"[Router] Обнаружена картинка во вложениях: {f.get('name')}")
                                async with aiofiles.open(f["path"], "rb") as fp:
                                    file_bytes = await fp.read()
                                b64 = base64.b64encode(file_bytes).decode()
                                content_blocks.append({
                                    "type": "image_url",
                                    "image_url": {"url": f"data:{f['mime']};base64,{b64}"}
                                })
                    
                    else:
                        # 2. ОБРАБОТКА ИСТОРИИ (Упрощенно, чтобы не перекачивать лишнее)
                        text_content = self._extract_text(raw_content)
                        if text_content:
                            content_blocks.append({"type": "text", "text": text_content})
                        
                        # Если в истории были картинки — сохраняем их как image_url для контекста Vision
                        if isinstance(raw_content, list):
                            for item in raw_content:
                                if isinstance(item, dict) and item.get("type") in ("image_url", "image"):
                                    content_blocks.append(item)

                    if content_blocks:
                        conversation.append(Message(role=Role.USER, content=content_blocks))
                    else:
                        conversation.append(Message(role=Role.USER, content="System: Empty message detected"))

                else:
                    conversation.append(Message(role=Role(role_str), content=raw_content))

            if not conversation:
                yield "Ошибка: не удалось распознать сообщения"
                return

            # ── Обработка выбранной модели из списка ──────────────────
            selected_model_id = body.get("model", "")
            
            # Модель в Open WebUI приходит как 'func_id.model_id' (напр. 'test2.qwen2.5')
            # Самый надежный способ: проверить, нет ли в строке ID одной из наших моделей
            known_ids = [m["id"] for m in self.pipes()]
            
            if selected_model_id not in known_ids:
                # Если в ID есть точка, пробуем отрезать префикс и проверить, не станет ли ID известным
                if "." in selected_model_id:
                    parts = selected_model_id.split(".", 1)
                    if parts[1] in known_ids:
                        selected_model_id = parts[1]
                    elif parts[0] in (self.id, "test", "test2"): # Запасной вариант для частых случаев
                        selected_model_id = parts[1]
            
            selected_model_id = selected_model_id.strip()
            
            if selected_model_id.startswith("header-"):
                yield f"⚠️ **Вы выбрали заголовок категории.**\n\nПожалуйста, откройте список моделей еще раз и выберите конкретную модель *под* строкой '{selected_model_id}'."
                return

            settings = get_settings()
            # Если выбрана конкретная модель (не 'smart-router'), используем её как основную
            if selected_model_id and selected_model_id != "smart-router":
                settings.model_general = selected_model_id
            else:
                settings.model_general = self.valves.CHAT_MODEL

            settings.model_vision = self.valves.VISION_MODEL
            settings.model_reasoning = self.valves.REASONING_MODEL
            settings.model_image_gen = self.valves.IMAGE_GEN_MODEL
            settings.model_audio = self.valves.AUDIO_MODEL

            request = ChatRequest(
                user_id=user_id,
                session_id=session_id,
                messages=conversation,
                metadata=body.get("metadata", {}) or {},
            )

            async with MWSClient() as client:
                orchestrator = WorkspaceOrchestrator(client=client, store=self._store)
                async for chunk in orchestrator.process_stream(request, __event_emitter__=__event_emitter__):
                    yield chunk

        finally:
            for path in downloaded_paths:
                try:
                    if os.path.exists(path):
                        os.unlink(path)
                except Exception:
                    pass
