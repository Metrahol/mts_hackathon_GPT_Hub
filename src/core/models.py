"""
src/core/models.py
─────────────────────────────────────────────────────────────
Все общие Pydantic-модели данных, используемые агентами.
"""

from __future__ import annotations
import re
from datetime import datetime
from enum import Enum
from typing import Any, Optional, Union, List
from uuid import uuid4
from pydantic import BaseModel, Field

# --- ИНТЕНТЫ ---

class IntentType(str, Enum):
    """Высокоуровневая классификация запроса пользователя."""
    TEXT = "TEXT"                               # Обычная генерация текста / вопросы
    IMAGE = "IMAGE"                             # Анализ изображения (VLM)
    FILE_ANALYSIS = "FILE_ANALYSIS"             # Анализ прикрепленного документа
    GENERATE_IMAGE = "GENERATE_IMAGE"           # Генерация нового изображения
    GENERATE_PRESENTATION = "GENERATE_PRESENTATION"  # Генерация PPTX
    GENERATE_DOCUMENT = "GENERATE_DOCUMENT"     # Генерация DOCX/PDF/текста в файл
    DIAGRAM = "DIAGRAM"                         # Mermaid-диаграммы / схемы
    WEB_SEARCH = "WEB_SEARCH"                   # Поиск в интернете через SearXNG
    WEB_PARSE = "WEB_PARSE"                     # Парсинг содержимого URL из сообщения
    DEEP_RESEARCH = "DEEP_RESEARCH"             # Многошаговое исследование по веб-источникам

class RouterDecision(BaseModel):
    intent: IntentType
    confidence: float = Field(ge=0.0, le=1.0)
    reasoning: str
    requires_tools: list[str] = Field(default_factory=list)
    pure_user_query: str = Field(default="")

# --- СООБЩЕНИЯ ---

class Role(str, Enum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"

class Message(BaseModel):
    role: Role
    content: Union[str, list[dict[str, Any]]]

    def to_api_dict(self, vision_supported: bool = True) -> dict:
        if isinstance(self.content, list):
            cleaned = []
            for item in self.content:
                if isinstance(item, dict):
                    ctype = item.get("type")
                    if ctype == "text":
                        cleaned.append(item)
                    elif ctype == "image_url":
                        if vision_supported:
                            cleaned.append(item)
                        else:
                            cleaned.append({"type": "text", "text": "[Image]"})
            return {"role": self.role.value, "content": cleaned if cleaned else "..."}
        
        if isinstance(self.content, str):
            # Очистка от тяжелых base64 если нужно
            if "data:image" in self.content:
                return {"role": self.role.value, "content": re.sub(r'data:image/[^;]+;base64,[^)]+', '[Image]', self.content)}
            return {"role": self.role.value, "content": self.content or "..."}
        return {"role": self.role.value, "content": "..."}

    def get_text_content(self) -> str:
        if isinstance(self.content, str): return self.content
        if isinstance(self.content, list):
            return " ".join([str(p.get("text", "")) for p in self.content if isinstance(p, dict) and p.get("type") == "text"]).strip()
        return ""

class ChatRequest(BaseModel):
    user_id: str = Field(default_factory=lambda: str(uuid4()))
    session_id: str = Field(default_factory=lambda: str(uuid4()))
    messages: list[Message]
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def last_user_message(self) -> str:
        for m in reversed(self.messages):
            if m.role == Role.USER: return m.get_text_content()
        return ""

    @property
    def has_images(self) -> bool:
        for m in self.messages:
            if m.role == Role.USER and isinstance(m.content, list):
                if any(isinstance(p, dict) and p.get("type") in ("image_url", "image") for p in m.content):
                    return True
        return False

    @property
    def has_files(self) -> bool:
        if not self.messages: return False
        text = str(self.messages[-1].content)
        return "### Context" in text or "### SYSTEM CONTEXT" in text or ".pdf" in text.lower()

    @property
    def has_audio(self) -> bool:
        if not self.messages or not self.messages[-1].content: return False
        return "[ТРАНСКРИПЦИЯ" in str(self.messages[-1].content)

    def get_sanitized_messages(self, intent: IntentType) -> list[Message]:
        """Умная очистка контекста для экономии места."""
        if intent == IntentType.FILE_ANALYSIS:
            return self.messages

        sanitized = []
        for i, m in enumerate(self.messages):
            content = m.content
            # Проверяем, является ли сообщение ПОСЛЕДНИМ в списке
            is_last = (i == len(self.messages) - 1)
            
            if m.role == Role.USER and isinstance(content, str):
                # Вырезаем тяжелые блоки RAG
                content = re.sub(r'### Context\n.*?(?=\n\n|\Z)', '', content, flags=re.DOTALL)
                content = re.sub(r'### SYSTEM CONTEXT\n.*?(?=\n\n|\Z)', '', content, flags=re.DOTALL)
                
                # ТРАНСКРИБИРОВАННЫЙ ТЕКСТ: Оставляем только в последнем сообщении
                if not is_last and intent != IntentType.IMAGE:
                    content = re.sub(r'\[ТРАНСКРИПЦИЯ.*?\].*?(?=\n\n|\Z)', '', content, flags=re.DOTALL)
                
                # BASE64 (КРИТИЧНО): Вырезаем все Base64 ссылки из истории, чтобы не убить контекстное окно
                if not is_last:
                    content = re.sub(r'data:[^;]+;base64,[^ \)\n\t]+', '[BASE64_DATA_REMOVED]', content)

                content = content.strip()
                if not content: content = "[Context hidden]"
            sanitized.append(Message(role=m.role, content=content))
        return sanitized

Message.model_rebuild()
ChatRequest.model_rebuild()

class ChatResponse(BaseModel):
    session_id: str
    intent: IntentType
    content: str
    facts_injected: list[str] = Field(default_factory=list)
    timestamp: datetime = Field(default_factory=datetime.utcnow)

class MemoryContext(BaseModel):
    facts: list[Fact] = Field(default_factory=list)

    def to_system_prompt_block(self) -> str:
        if not self.facts: return ""
        lines = ["[Memory - Known Facts]"]
        for i, f in enumerate(self.facts, 1):
            lines.append(f"{i}. [{f.category.upper()}] {f.content}")
        return "\n".join(lines)

class Context(BaseModel):
    """
    Контекст выполнения задачи.
    Содержит очищенный запрос, результаты работы инструментов и состояние памяти.
    """
    user_message: str
    decision: RouterDecision
    tool_context: str = ""
    memory_ctx: MemoryContext = Field(default_factory=MemoryContext)
    history: list[Message] = Field(default_factory=list) # Память для разрешения ссылок "на ту же тему"

class Fact(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    user_id: str
    content: str
    category: str = "general"
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)

    def to_chroma_metadata(self) -> dict[str, Any]:
        """Преобразование в метаданные для ChromaDB (только примитивные типы)."""
        return {
            "user_id": self.user_id,
            "category": self.category,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }

# --- MemoryContext and helper methods removed (moved up) ---
