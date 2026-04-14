"""
src/tools/web_parse.py
─────────────────────────────────────────────────────────────
Инструмент парсинга веб-страниц по URL.

Когда пользователь отправляет ссылку, этот модуль:
1. Скачивает HTML страницы (httpx, с таймаутом и редиректами).
2. Очищает контент через BeautifulSoup (убирает nav/footer/скрипты).
3. Возвращает чистый текст, обрезанный до _MAX_CHARS символов.
"""

from __future__ import annotations

import re
from typing import Optional

import httpx
from loguru import logger

# ── Константы ────────────────────────────────────────────────
_MAX_CHARS = 8000          # Лимит текста — не перегружаем контекст
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36 MWS-Workspace/1.0"
)
_BLOCK_TAGS = [
    "script", "style", "nav", "footer", "header", "aside",
    "noscript", "iframe", "svg", "form", "button",
]


def extract_urls(text: str) -> list[str]:
    """Извлекает все HTTP(S)-ссылки из текста."""
    return re.findall(r"https?://[^\s\)\]>\"']+", text)


def extract_first_url(text: str) -> Optional[str]:
    """Возвращает первую найденную HTTP(S)-ссылку или None."""
    urls = extract_urls(text)
    return urls[0] if urls else None


async def parse_url(url: str) -> str:
    """
    Загружает страницу по URL и возвращает её чистый текстовый контент.

    Args:
        url: адрес страницы.

    Returns:
        Markdown-блок с URL и текстом страницы, или сообщение об ошибке.
    """
    headers = {
        "User-Agent": _USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ru,en;q=0.9",
    }

    try:
        async with httpx.AsyncClient(
            timeout=20.0,
            follow_redirects=True,
            headers=headers,
        ) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            content_type = resp.headers.get("content-type", "")

            # Проверяем, что это HTML (не PDF, не изображение)
            if "text/html" not in content_type and "application/xhtml" not in content_type:
                logger.info(f"[WebParse] {url} — не HTML ({content_type}), пропускаем")
                return (
                    f"ℹ️ URL `{url}` указывает на нетекстовый ресурс "
                    f"(`{content_type}`). Текстовый контент недоступен."
                )

            html = resp.text

    except httpx.TimeoutException:
        logger.warning(f"[WebParse] Таймаут при загрузке {url}")
        return f"⚠️ Таймаут при загрузке страницы `{url}`."
    except httpx.HTTPStatusError as e:
        logger.warning(f"[WebParse] HTTP {e.response.status_code} для {url}")
        return f"⚠️ Ошибка загрузки `{url}`: HTTP {e.response.status_code}."
    except Exception as e:
        logger.error(f"[WebParse] Ошибка для {url}: {e}")
        return f"⚠️ Не удалось загрузить `{url}`: {e}"

    # ── Парсинг HTML → чистый текст ──────────────────────────
    text = _extract_text(html)

    if not text.strip():
        return f"⚠️ Страница `{url}` не содержит текста (возможно JavaScript-only)."

    # Обрезаем и формируем результат
    truncated = False
    if len(text) > _MAX_CHARS:
        text = text[:_MAX_CHARS]
        truncated = True

    result = f"### Содержимое страницы: {url}\n\n{text}"
    if truncated:
        result += f"\n\n*...[Текст обрезан до {_MAX_CHARS} символов]*"

    logger.info(f"[WebParse] {url} — извлечено {len(text)} символов")
    return result


def _extract_text(html: str) -> str:
    """Извлекает текст из HTML через BeautifulSoup."""
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "lxml")

        # Убираем шумные теги
        for tag in soup(_BLOCK_TAGS):
            tag.decompose()

        # Убираем комментарии
        from bs4 import Comment
        for comment in soup.find_all(string=lambda t: isinstance(t, Comment)):
            comment.extract()

        # Пробуем найти основной контент
        main = (
            soup.find("main")
            or soup.find("article")
            or soup.find(id=re.compile(r"content|main|article", re.I))
            or soup.find(class_=re.compile(r"content|main|article|post|body", re.I))
            or soup.body
        )

        target = main if main else soup
        text = target.get_text(separator="\n", strip=True)

        # Убираем дублирующиеся пустые строки
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    except ImportError:
        # Запасной вариант без bs4 (не должно случиться, но на всякий случай)
        logger.warning("[WebParse] BeautifulSoup не найден, использую regex fallback")
        text = re.sub(r"<[^>]+>", " ", html)
        text = re.sub(r"\s+", " ", text).strip()
        return text
