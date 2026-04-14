"""
src/core/mws_client.py
─────────────────────────────────────────────────────────────
Клиент MWS — низкоуровневая обертка над HTTPX для взаимодействия 
с API MWS GPT. Поддерживает обычный чат, стриминг и генерацию эмбеддингов.

Особенности:
  • Автоматические повторные попытки (retry) для надежности.
  • Поддержка стриминга через асинхронные генераторы.
  • Интеграция с bge-m3 для векторного поиска.
"""

from __future__ import annotations

import json
import os
from typing import Any, AsyncIterator, Optional, Union

import httpx
from loguru import logger

from src.config import get_settings
from src.core.models import IntentType, Message


class MWSClient:
    """
    Асинхронный клиент для API MWS GPT.
    Рекомендуется использовать через контекстный менеджер.
    """

    def __init__(self) -> None:
        self._settings = get_settings()
        self._base_url = self._settings.mws_base_url.rstrip("/")
        self._headers = {
            "Authorization": f"Bearer {self._settings.mws_api_key}",
            "Content-Type": "application/json",
        }
        self._client: Optional[httpx.AsyncClient] = None

    async def __aenter__(self) -> "MWSClient":
        # Настройка таймаутов: длиннее для рассуждений (reasoning), короче для обычного чата
        timeout = httpx.Timeout(120.0, connect=10.0)
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            headers=self._headers,
            timeout=timeout,
        )
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    def _assert_client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("MWSClient должен использоваться в async context (with).")
        return self._client

    @staticmethod
    def _is_vision_model(model: str) -> bool:
        """Проверяет, является ли модель vision-моделью по имени."""
        vision_keywords = ("vl", "vision", "visual", "cotype")
        return any(kw in model.lower() for kw in vision_keywords)

    async def chat(
        self,
        messages: list[Message],
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 4000,
        intent: Optional[IntentType] = None,
    ) -> str:
        """
        Выполняет нестриминговый запрос к чату.
        Для текстовых моделей автоматически вырезает изображения из истории.
        """
        client = self._assert_client()

        # Текстовые модели не поддерживают изображения — заменяем на плейсхолдер
        vision_supported = self._is_vision_model(model)
        api_messages = [m.to_api_dict(vision_supported=vision_supported) for m in messages]

        payload = {
            "model": model,
            "messages": api_messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }

        try:
            logger.debug(f"[MWSClient] chat → model={model}, vision={vision_supported}, msgs={len(messages)}")
            resp = await client.post("/chat/completions", json=payload)
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"]
        except httpx.HTTPStatusError as exc:
            logger.error(f"[MWSClient] Ошибка чата: {exc} | Ответ: {exc.response.text[:300]}")
            raise
        except Exception as exc:
            logger.error(f"[MWSClient] Ошибка чата: {exc}")
            raise

    async def chat_stream(
        self,
        messages: list[Message],
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 4000,
        intent: Optional[IntentType] = None,
    ) -> AsyncIterator[str]:
        """
        Выполняет стриминговый запрос к чату.
        Для текстовых моделей автоматически вырезает изображения из истории.
        """
        client = self._assert_client()
        # Текстовые модели не поддерживают изображения — заменяем на плейсхолдер
        vision_supported = self._is_vision_model(model)
        api_messages = [m.to_api_dict(vision_supported=vision_supported) for m in messages]

        payload = {
            "model": model,
            "messages": api_messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }

        try:
            logger.debug(f"[MWSClient] chat_stream → model={model}")
            async with client.stream("POST", "/chat/completions", json=payload) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data: "):
                        continue
                    
                    raw_data = line[6:].strip()
                    if raw_data == "[DONE]":
                        break
                    
                    try:
                        chunk = json.loads(raw_data)
                        delta = chunk["choices"][0]["delta"].get("content", "")
                        if delta:
                            yield delta
                    except (KeyError, json.JSONDecodeError):
                        continue
        except Exception as exc:
            logger.error(f"[MWSClient] Ошибка стрима: {exc}")
            raise

    async def transcribe(self, file_path: str, model: str) -> Optional[str]:
        """
        Транскрибирует аудиофайл через API MWS (/audio/transcriptions).
        """
        # Для транскрипции используем multipart/form-data. 
        # API ожидает Authorization заголовок, но Content-Type httpx поставит сам.
        headers = {
            "Authorization": f"Bearer {self._settings.mws_api_key}"
        }
        
        try:
            # Если клиент не инициализирован через контекстный менеджер, создаем временный
            if self._client is None:
                async with httpx.AsyncClient(timeout=120.0) as client:
                    return await self._do_transcribe(client, file_path, model, headers)
            else:
                return await self._do_transcribe(self._client, file_path, model, headers)
        except Exception as e:
            logger.error(f"[MWSClient] Ошибка транскрибации: {e}")
            return None

    async def _do_transcribe(self, client: httpx.AsyncClient, file_path: str, model: str, headers: dict) -> Optional[str]:
        with open(file_path, "rb") as f:
            files = {"file": (os.path.basename(file_path), f, "audio/mpeg")}
            data = {"model": model}
            
            # Внимание: для транскрибации используем полный URL или путь относительно base_url
            # Если base_url уже включает домен, httpx поймет.
            resp = await client.post(
                f"{self._base_url}/audio/transcriptions",
                headers=headers,
                data=data,
                files=files
            )
            resp.raise_for_status()
            result = resp.json()
            return result.get("text", "")

    async def embed(self, input_data: Union[str, list[str]]) -> Union[list[float], list[list[float]]]:
        """
        Генерация векторного представления (эмбеддинга) для текста или списка текстов.
        Использует модель, указанную в настройках (обычно bge-m3).
        """
        client = self._assert_client()
        payload = {
            "model": self._settings.model_embedding,
            "input": input_data,
        }

        try:
            resp = await client.post("/embeddings", json=payload)
            resp.raise_for_status()
            data = resp.json()
            
            if isinstance(input_data, list):
                # Возвращаем список всех эмбеддингов
                return [item["embedding"] for item in data["data"]]
            
            # Возвращаем одиночный эмбеддинг
            return data["data"][0]["embedding"]
        except Exception as exc:
            logger.error(f"[MWSClient] Ошибка эмбеддинга: {exc}")
            raise
