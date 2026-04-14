"""
src/core/utils.py
─────────────────────────────────────────────────────────────
Общие утилиты для работы с данными и LLM.
"""

import json
import re
from typing import Any, Optional, Union
from loguru import logger

def parse_json_robust(text: str) -> Optional[Union[dict, list]]:
    """
    Надежное извлечение и парсинг JSON из текста, который может содержать
    рассуждения (<think>), markdown-разметку или лишний текст.
    """
    if not text:
        return None

    # 1. Удаляем блоки <think>...</think>
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    
    # 2. Удаляем markdown-блоки ```json ... ``` или просто ``` ... ```
    cleaned = re.sub(r"```(?:json)?\s*", "", cleaned).strip().rstrip("`").strip()

    # 3. Пытаемся распарсить как есть (может там чистый JSON)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # 4. Ищем все потенциальные JSON объекты {...} или массивы [...]
    # Используем более сложную логику поиска блоков с учетом вложенности
    # или хотя бы просто ищем от первой { до последней }
    
    # Пытаемся найти все блоки, похожие на JSON
    candidates = []
    
    # Ищем объекты {...}
    obj_matches = re.finditer(r"(\{.*\})", cleaned, re.DOTALL)
    for match in obj_matches:
        candidates.append(match.group(1))
        
    # Ищем массивы [...]
    arr_matches = re.finditer(r"(\[.*\])", cleaned, re.DOTALL)
    for match in arr_matches:
        candidates.append(match.group(1))

    # Если ничего не нашли через regex на очищенном тексте, пробуем на оригинале
    if not candidates:
        obj_matches = re.finditer(r"(\{.*\})", text, re.DOTALL)
        for match in obj_matches:
            candidates.append(match.group(1))
        arr_matches = re.finditer(r"(\[.*\])", text, re.DOTALL)
        for match in arr_matches:
            candidates.append(match.group(1))

    # 5. Сортируем кандидатов по длине (обычно самый длинный - это искомый JSON)
    # и пробуем парсить от длинных к коротким
    candidates.sort(key=len, reverse=True)

    for candidate in candidates:
        try:
            # Иногда regex захватывает лишние } в конце, попробуем обрезать
            candidate = candidate.strip()
            return json.loads(candidate)
        except json.JSONDecodeError:
            # Пробуем более агрессивную очистку для конкретного кандидата
            try:
                # Находим индекс первой {/[ и последней }/]
                first_idx = min((candidate.find('{'), candidate.find('[')))
                if first_idx == -1: first_idx = max((candidate.find('{'), candidate.find('[')))
                
                last_idx = max((candidate.rfind('}'), candidate.rfind(']')))
                
                if first_idx != -1 and last_idx != -1 and last_idx > first_idx:
                    sub_candidate = candidate[first_idx:last_idx+1]
                    return json.loads(sub_candidate)
            except:
                continue

    logger.warning(f"Failed to parse JSON from text: {text[:200]}...")
    return None
