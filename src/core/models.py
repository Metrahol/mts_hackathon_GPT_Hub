"""
src/core/models.py
─────────────────────────────────────────────────────────────
Все общие Pydantic-модели данных, используемые агентами, хранилищем 
и инструментами. Хранение их здесь предотвращает циклический импорт 
и обеспечивает единый стандарт данных.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Optional, Union
from uuid import uuid4

from pydantic import BaseModel, Field


# ╔══════════════════════════════════════════════════════════╗
# ║  ИНТЕНТЫ / РОУТИНГ                                       ║
# ╚══════════════════════════════════════════════════════════╝

class IntentType(str, Enum):
    """Высокоуровневая классификация запроса пользователя."""
    TEXT = "TEXT"                               # Обычная генерация текста / вопросы
    IMAGE = "IMAGE"                             # Анализ изображения (VLM)
    FILE_ANALYSIS = "FILE_ANALYSIS"             # Анализ прикрепленного документа
    GENERATE_IMAGE = "GENERATE_IMAGE"           # Генерация нового изображения
    GENERATE_PRESENTATION = "GENERATE_PRESENTATION"  # Генерация PPTX
    WEB_SEARCH = "WEB_SEARCH"                   # Поиск в интернете через SearXNG
    WEB_PARSE = "WEB_PARSE"                     # Парсинг содержимого URL из сообщения


    DEEP_RESEARCH = "DEEP_RESEARCH"             # РњРЅРѕРіРѕС€Р°РіРѕРІРѕРµ РёСЃСЃР»РµРґРѕРІР°РЅРёРµ СЃ РїРѕРёСЃРєРѕРј Рё С‡С‚РµРЅРёРµРј РёСЃС‚РѕС‡РЅРёРєРѕРІ


class RouterDecision(BaseModel):
    """Результат работы умного роутера интентов."""
    intent: IntentType
    confidence: float = Field(ge=0.0, le=1.0, description="Уверенность классификации 0-1")
    reasoning: str = Field(description="Пошаговое рассуждение (Chain-of-Thought)")
    requires_tools: list[str] = Field(default_factory=list,
                                      description="Список инструментов, которые нужно вызвать")
    pure_user_query: str = Field(default="", description="Очищенный запрос без системных артефактов")

    class Config:
        json_schema_extra = {
            "example": {
                "intent": "TEXT",
                "confidence": 0.97,
                "reasoning": "Пользователь просто поздоровался...",
                "requires_tools": [],
            }
        }


# ╔══════════════════════════════════════════════════════════╗
# ║  СООБЩЕНИЯ ЧАТА                                          ║
# ╚══════════════════════════════════════════════════════════╝

class Role(str, Enum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


class Message(BaseModel):
    role: Role
    content: Union[str, list[dict[str, Any]]]

    def to_api_dict(self, vision_supported: bool = True) -> dict:
        """
        Преобразование в словарь, совместимый с OpenAI API, с очисткой контента.
        """
        if isinstance(self.content, list):
            cleaned = []
            for item in self.content:
                if not isinstance(item, dict):
                    continue
                
                ctype = item.get("type")
                if ctype == "text":
                    text = item.get("text", "").strip()
                    if text:
                        cleaned.append({"type": "text", "text": text})
                elif ctype == "image_url":
                    if vision_supported:
                        cleaned.append(item)
                    else:
                        cleaned.append({"type": "text", "text": "[Пользователь загрузил изображение]"})
                elif "text" in item:
                    cleaned.append({"type": "text", "text": str(item["text"])})
            
            if not cleaned:
                return {"role": self.role.value, "content": "..."}
            return {"role": self.role.value, "content": cleaned}
            
        if isinstance(self.content, str):
            if "data:image" in self.content and ";base64," in self.content:
                import re
                cleaned_content = re.sub(r'data:image/[^;]+;base64,[^)]+', '[Изображение]', self.content)
                return {"role": self.role.value, "content": cleaned_content}
            return {"role": self.role.value, "content": self.content or "..."}
        
        return {"role": self.role.value, "content": self.content or "..."}

    def get_text_content(self) -> str:
        """
        Извлекает только текстовую часть из контента.
        """
        if isinstance(self.content, str):
            return self.content
        
        text_parts = []
        if isinstance(self.content, list):
            for part in self.content:
                if isinstance(part, dict) and part.get("type") == "text":
                    text_parts.append(str(part.get("text", "")))
        return " ".join(text_parts).strip()


class ChatRequest(BaseModel):
    """Входящий запрос от пользователя / пайплайна OpenWebUI."""
    user_id: str = Field(default_factory=lambda: str(uuid4()))
    session_id: str = Field(default_factory=lambda: str(uuid4()))
    messages: list[Message]
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def last_user_message(self) -> str:
        """Возвращает только текст последнего сообщения пользователя."""
        for m in reversed(self.messages):
            if m.role == Role.USER:
                return m.get_text_content()
        return ""

    @property
    def has_images(self) -> bool:
        """Проверяет наличие изображений во ВСЕЙ истории диалога."""
        for m in self.messages:
            if m.role == Role.USER and isinstance(m.content, list):
                # Если хоть в одном сообщении пользователя есть картинка - фиксируем Vision-режим
                has_img = any(
                    isinstance(p, dict) and p.get("type") in ("image_url", "image")
                    for p in m.content
                )
                if has_img:
                    return True
        return False


Message.model_rebuild()
ChatRequest.model_rebuild()


class ChatResponse(BaseModel):
    """Финальный расширенный ответ."""
    session_id: str
    intent: IntentType
    content: str
    facts_injected: list[str] = Field(default_factory=list)
    tools_used: list[str] = Field(default_factory=list)
    latency_ms: float = 0.0
    timestamp: datetime = Field(default_factory=datetime.utcnow)


# ╔══════════════════════════════════════════════════════════╗
# ║  ПАМЯТЬ / RAG                                            ║
# ╚══════════════════════════════════════════════════════════╝

class Fact(BaseModel):
    """Одиночный атомарный факт о пользователе."""
    id: str = Field(default_factory=lambda: str(uuid4()))
    user_id: str
    content: str = Field(description="Факт на естественном языке")
    category: str = Field(default="general",
                          description="Тег категории")
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)

    def to_chroma_metadata(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "category": self.category,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


class MemoryContext(BaseModel):
    """Собранная долгосрочная память."""
    facts: list[Fact] = Field(default_factory=list)

    def to_system_prompt_block(self) -> str:
        if not self.facts:
            return ""
        lines = ["[Long-Term Memory — Known Facts About This User]"]
        for i, fact in enumerate(self.facts, 1):
            lines.append(f"{i}. [{fact.category.upper()}] {fact.content}")
        return "\n".join(lines)
