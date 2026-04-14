"""
src/agents/memory_agent.py
─────────────────────────────────────────────────────────────
Агент долгосрочной памяти.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Optional

import numpy as np
from loguru import logger

from src.config import get_settings
from src.core.models import Fact, MemoryContext, Message, Role
from src.core.mws_client import MWSClient
from src.storage.chroma_store import ChromaMemoryStore
from src.core.utils import parse_json_robust

_settings = get_settings()

# ── Extraction prompt (English) ───────────────────────────
_FACT_EXTRACTION_SYSTEM = """You are a highly conservative personal information extractor.
Your goal is to extract atoms of knowledge about the USER from the dialogue.

RULES:
1. ONLY extract facts that the USER explicitly stated.
2. ABSOLUTELY IGNORE any assumptions, guesses, guesses, or suggestions made by the Assistant.
3. If the Assistant says "I see you like Python" and the User hasn't confirmed it yet, it is NOT a fact.
4. Each fact must be a single self-contained atomic sentence.
5. Facts must be durable (e.g., "User is a coder"), not ephemeral (e.g., "User just said hello").
6. If no new information is provided- DO NOT record conversational filler or temporary questions.
- If NO NEW FACTS are found, return exactly this: []
- Your response MUST be a valid JSON list of objects.

Example of good response:
[{"content": "User lives in Moscow", "category": "location"}]

Example if nothing found:
[]
"""


def cosine_similarity(v1: list[float], v2: list[float]) -> float:
    """Вычисление косинусного сходства между векторами."""
    n1 = np.array(v1)
    n2 = np.array(v2)
    return np.dot(n1, n2) / (np.linalg.norm(n1) * np.linalg.norm(n2))


class FactExtractor:
    """
    Извлечение фактов из диалога.
    """

    def __init__(self, client: MWSClient, store: ChromaMemoryStore) -> None:
        self._client = client
        self._store = store

    async def extract_and_store(
        self,
        user_id: str,
        user_message: str,
        assistant_reply: str,
        existing_facts: Optional[list[Fact]] = None,
    ) -> list[Fact]:
        """
        Извлекает факты и сохраняет их.
        """
        user_content = (
            f"### INSTRUCTIONS\nExtract only what the USER said in his LAST MESSAGE.\n\n"
            f"### DIALOGUE TURN\n"
            f"USER STATED: \"{user_message}\"\n"
            f"ASSISTANT REPLIED: \"{assistant_reply[:500]}\"\n"
        )

        messages = [
            Message(role=Role.SYSTEM, content=_FACT_EXTRACTION_SYSTEM),
            Message(role=Role.USER, content=user_content),
        ]

        async with MWSClient() as client:
            try:
                # Пытаемся извлечь факты основной моделью
                raw = await client.chat(
                    messages=messages,
                    model=_settings.model_general,
                    temperature=0.0,
                    max_tokens=4096,
                )
            except Exception as exc:
                # Если 401 (модель недоступна для команды) или другая ошибка — откатываемся на mws-gpt-alpha
                logger.warning(f"⚠️ [FALLBACK] Память: модель {_settings.model_general} сбойнула ({exc}). Переключаюсь на mws-gpt-alpha...")
                raw = await client.chat(
                    messages=messages,
                    model="mws-gpt-alpha",
                    temperature=0.0,
                    max_tokens=2048,
                )

            try:
                # logger.info(f"[FactExtractor] Raw response: {raw}")
                candidates = self._parse_facts(raw, user_id)
            except Exception as exc:
                logger.error(f"[FactExtractor] Ошибка парсинга: {exc}")
                return []

            if not candidates:
                return []

            # Шаг 1: Дедупликация новой пачки
            unique_new_facts: list[Fact] = []
            if candidates:
                candidate_texts = [f.content for f in candidates]
                candidate_embeddings = await client.embed(candidate_texts)
                
                for i, (fact, emb) in enumerate(zip(candidates, candidate_embeddings)):
                    is_duplicate = False
                    for j in range(len(unique_new_facts)):
                        if cosine_similarity(emb, unique_new_facts[j].content_embedding) if hasattr(unique_new_facts[j], 'content_embedding') else 0.0 > 0.85:
                            is_duplicate = True
                            break
                    if not is_duplicate:
                        unique_new_facts.append(fact)

            if not unique_new_facts:
                return []

            # Шаг 2: Проверка по существующей памяти
            final_facts_to_save: list[Fact] = []
            final_embeddings: list[list[float]] = []
            
            new_embeddings = await client.embed([f.content for f in unique_new_facts])

            existing_embeddings = []
            if existing_facts:
                existing_texts = [f.content for f in existing_facts]
                existing_embeddings = await client.embed(existing_texts)

            for new_fact, new_emb in zip(unique_new_facts, new_embeddings):
                is_duplicate = False
                for ex_emb in existing_embeddings:
                    if cosine_similarity(new_emb, ex_emb) > 0.85:
                        is_duplicate = True
                        break
                
                if not is_duplicate:
                    final_facts_to_save.append(new_fact)
                    final_embeddings.append(new_emb)

        if not final_facts_to_save:
            return []

        # Шаг 3: Сохранение
        await asyncio.to_thread(
            self._store.upsert_facts_batch, final_facts_to_save, final_embeddings
        )
        return final_facts_to_save

    def _parse_facts(self, raw: str, user_id: str) -> list[Fact]:
        """Парсинг JSON из ответа модели с поддержкой расширенных структур."""
        # 0. Предварительная очистка от мусора типа "Here is the JSON:"
        match = re.search(r'\[.*\]', raw, re.DOTALL)
        if match:
            raw = match.group(0)

        data = parse_json_robust(raw)

        # 1. Если модель обернула список в объект {"facts": [...]} или {"data": [...]}
        if isinstance(data, dict):
            for key in ["facts", "data", "results", "items"]:
                if key in data and isinstance(data[key], list):
                    data = data[key]
                    break
        
        # 2. Если все еще не список, проверяем, не пустой ли это объект
        if not data or not isinstance(data, list):
            # Если это был пустой словарь или None, это нормально (нет фактов)
            if data == {} or data is None:
                return []
            logger.warning(f"[FactExtractor] JSON массив не найден в ответе (тип: {type(data)})")
            return []

        facts: list[Fact] = []
        for item in data:
            if isinstance(item, dict) and "content" in item:
                facts.append(
                    Fact(
                        user_id=user_id,
                        content=item["content"].strip(),
                        category=item.get("category", "other"),
                    )
                )
        return facts
        


class ContextInjector:
    """
    Инъекция фактов из памяти в промпт.
    """

    def __init__(self, client: MWSClient, store: ChromaMemoryStore) -> None:
        self._client = client
        self._store = store

    async def get_memory_context(
        self,
        user_id: str,
        query_text: str,
        n_results: Optional[int] = None,
    ) -> MemoryContext:
        """
        Извлечение фактов.
        """
        k = n_results or _settings.memory_top_k
        fact_count = await asyncio.to_thread(self._store.count, user_id)
        if fact_count == 0:
            return MemoryContext(facts=[])

        try:
            query_vector = await self._client.embed(query_text)
        except Exception:
            return MemoryContext(facts=[])

        facts = await asyncio.to_thread(
            self._store.query_facts,
            user_id,
            query_vector,
            k,
        )
        return MemoryContext(facts=facts)
