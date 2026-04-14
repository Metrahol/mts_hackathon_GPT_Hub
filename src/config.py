"""
src/config.py
─────────────────────────────────────────────────────────────
Управление конфигурацией проекта через Pydantic Settings.
"""

import os
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    Настройки приложения.
    """
    model_config = SettingsConfigDict(
        env_file=".env", 
        env_file_encoding="utf-8",
        extra="ignore"
    )

    # ── MWS API ──────────────────────────────────────────────
    mws_api_key: str = Field(..., env="MWS_API_KEY")
    mws_base_url: str = Field(default="https://api.gpt.mws.ru/v1")

    # ── Выбор моделей ────────────────────────────────────────
    model_general: str = Field(default="mws-gpt-alpha")
    model_vision: str = Field(default="cotype-pro-vl-32b")
    model_reasoning: str = Field(default="deepseek-r1-distill-qwen-32b")
    model_image_gen: str = Field(default="qwen-image-lightning")
    model_audio: str = Field(default="whisper-medium")
    model_embedding: str = Field(default="bge-m3")

    # ── SearXNG (веб-поиск) ─────────────────────────────────
    searxng_base_url: str = Field(default="http://localhost:8888")

    # ── Хранилище (ChromaDB) ─────────────────────────────────
    chroma_persist_directory: str = Field(default="chroma_data")
    memory_collection_name: str = Field(default="user_memory")
    memory_top_k: int = Field(default=10)

    # ── Приложение ───────────────────────────────────────────
    log_level: str = Field(default="INFO")
    debug_mode: bool = Field(default=False)


@lru_cache()
def get_settings() -> Settings:
    """
    Возвращает синглтон настроек.
    """
    return Settings()
