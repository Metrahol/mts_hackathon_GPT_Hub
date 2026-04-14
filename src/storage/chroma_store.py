"""
src/storage/chroma_store.py
─────────────────────────────────────────────────────────────
Уровень хранения на базе ChromaDB.
Управляет сохранением и поиском долгосрочной памяти пользователя 
с использованием векторных эмбеддингов.

Особенности:
  • Локальное персистентное хранение.
  • Семантический поиск через эмбеддинги mws-gpt (bge-m3).
  • Фильтрация по user_id для безопасности данных.
"""

from __future__ import annotations

import os
import asyncio
from datetime import datetime
from typing import Any, Optional

import chromadb
from chromadb.config import Settings as ChromaSettings
from loguru import logger

from src.config import get_settings
from src.core.models import Fact


class ChromaMemoryStore:
    """
    Обертка над ChromaDB для хранения фактов о пользователях.
    """

    def __init__(self) -> None:
        self._settings = get_settings()
        
        # Создаем директорию для базы, если она не существует
        os.makedirs(self._settings.chroma_persist_directory, exist_ok=True)

        # Инициализация клиента Chroma
        self._client = chromadb.PersistentClient(
            path=self._settings.chroma_persist_directory,
            settings=ChromaSettings(allow_reset=True),
        )

        # Подключаемся к коллекции (или создаем новую)
        self._collection = self._client.get_or_create_collection(
            name=self._settings.memory_collection_name,
            metadata={"hnsw:space": "cosine"}, # Косинусное сходство для bge-m3
        )
        self._lock = asyncio.Lock()
        logger.info(f"[ChromaStore] Загружена коллекция '{self._settings.memory_collection_name}' ({self._collection.count()} документов)")

    def count(self, user_id: str) -> int:
        """Возвращает количество фактов для конкретного пользователя."""
        try:
            # count() в ChromaDB не поддерживает фильтрацию.
            # Используем get() с фильтром по user_id.
            results = self._collection.get(where={"user_id": user_id}, include=[])
            return len(results["ids"])
        except Exception as exc:
            logger.error(f"[ChromaStore] Ошибка при подсчете фактов: {exc}")
            return 0

    def add_fact(self, fact: Fact, embedding: list[float]) -> None:
        """Добавляет один факт."""
        self.upsert_facts_batch([fact], [embedding])

    async def upsert_facts_batch(self, facts: list[Fact], embeddings: list[list[float]]) -> None:
        """
        Массовое добавление или обновление фактов в векторном хранилище.
        """
        async with self._lock:
            try:
                self._collection.upsert(
                    ids=[f.id for f in facts],
                    embeddings=embeddings,
                    metadatas=[f.to_chroma_metadata() for f in facts],
                    documents=[f.content for f in facts],
                )
            except Exception as exc:
                logger.error(f"[ChromaStore] Ошибка при массовом добавлении фактов: {exc}")
                raise

    def query_facts(
        self, 
        user_id: str, 
        query_embedding: list[float], 
        top_k: Optional[int] = None
    ) -> list[Fact]:
        """Семантический поиск фактов."""
        return self.hybrid_search("", query_embedding, user_id, top_k)

    def hybrid_search(
        self,
        query_text: str,
        query_embedding: list[float],
        user_id: str,
        top_k: Optional[int] = None
    ) -> list[Fact]:
        """
        Поиск фактов. В текущей реализации — семантический поиск с фильтрацией по user_id.
        """
        k = top_k or self._settings.memory_top_k
        
        try:
            results = self._collection.query(
                query_embeddings=[query_embedding],
                n_results=k,
                where={"user_id": user_id},
            )

            facts: list[Fact] = []
            if not results["ids"] or not results["ids"][0]:
                return facts

            for i in range(len(results["ids"][0])):
                meta = results["metadatas"][0][i]
                created_at_str = meta.get("created_at")
                updated_at_str = meta.get("updated_at")
                
                # Парсим даты с фоллбэком на текущее время
                now = datetime.utcnow()
                created_at = datetime.fromisoformat(created_at_str) if created_at_str else now
                updated_at = datetime.fromisoformat(updated_at_str) if updated_at_str else created_at

                facts.append(
                    Fact(
                        id=results["ids"][0][i],
                        user_id=str(meta.get("user_id", "unknown")),
                        content=results["documents"][0][i],
                        category=str(meta.get("category", "general")),
                        created_at=created_at,
                        updated_at=updated_at,
                    )
                )
            return facts
        except Exception as exc:
            logger.error(f"[ChromaStore] Ошибка при поиске: {exc}")
            return []

    async def delete_all_user_facts(self, user_id: str) -> None:
        """Полная очистка памяти пользователя."""
        async with self._lock:
            try:
                self._collection.delete(where={"user_id": user_id})
                logger.info(f"[ChromaStore] Вся память удалена для user={user_id[:8]}")
            except Exception as exc:
                logger.error(f"[ChromaStore] Ошибка при удалении данных: {exc}")
