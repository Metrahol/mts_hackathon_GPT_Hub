"""
src/tools/web_search.py
─────────────────────────────────────────────────────────────
Инструмент веб-поиска через SearXNG.

SearXNG — self-hosted мета-поисковик с JSON API.
URL экземпляра задаётся через SEARXNG_BASE_URL в .env
(по умолчанию http://localhost:8080 — локальный Docker-контейнер).
"""

from __future__ import annotations

import re
from typing import Optional

import httpx
from loguru import logger

# ── Максимум символов на сниппет (чтобы не переполнить контекст) ──
_MAX_SNIPPET_LEN = 300
_MAX_TOTAL_CHARS = 6000


async def search_web(
    query: str,
    searxng_base_url: str,
    num_results: int = 6,
    language: str = "ru",
) -> str:
    """
    Выполняет веб-поиск через SearXNG JSON API.

    Args:
        query: поисковый запрос.
        searxng_base_url: базовый URL SearXNG (напр. http://localhost:8080).
        num_results: сколько результатов вернуть.
        language: язык поиска.

    Returns:
        Строка в Markdown с пронумерованными результатами.
    """
    base_url = searxng_base_url.rstrip("/")
    params = {
        "q": query,
        "format": "json",
        "language": language,
        "safesearch": "0",
        "engines": "google,bing,duckduckgo,yandex",
    }

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(f"{base_url}/search", params=params)
            resp.raise_for_status()

            # Проверяем Content-Type — если пришёл HTML, значит SearXNG не отвечает
            # (скорее всего OpenWebUI или другой сервис занял порт)
            content_type = resp.headers.get("content-type", "")
            if "text/html" in content_type:
                logger.warning(
                    f"[WebSearch] SearXNG вернул HTML вместо JSON "
                    f"(Content-Type: {content_type}). "
                    f"Проверьте, что SearXNG запущен на {base_url}."
                )
                return (
                    f"⚠️ Сервис веб-поиска недоступен. "
                    f"SearXNG должен быть запущен на {base_url}.\n"
                    f"Запустите: `docker run -d -p 8888:8080 "
                    f"-v ./searxng/config:/etc/searxng searxng/searxng`"
                )

            if not resp.content:
                logger.warning(f"[WebSearch] Пустой ответ от SearXNG на {base_url}")
                return f"⚠️ SearXNG вернул пустой ответ. Проверьте, что JSON-формат включён в settings.yml."

            data = resp.json()

    except httpx.ConnectError:
        logger.warning(f"[WebSearch] SearXNG недоступен по адресу {base_url}")
        return (
            f"⚠️ Веб-поиск недоступен: SearXNG не запущен на {base_url}.\n"
            f"Запустите: `docker run -d -p 8888:8080 "
            f"-v ./searxng/config:/etc/searxng searxng/searxng`"
        )
    except httpx.HTTPStatusError as e:
        logger.warning(f"[WebSearch] HTTP ошибка: {e}")
        return f"⚠️ Ошибка веб-поиска: HTTP {e.response.status_code}."
    except Exception as e:
        logger.error(f"[WebSearch] Неожиданная ошибка: {e}")
        return f"⚠️ Ошибка веб-поиска: {e}"

    results = data.get("results", [])

    # Инфобоксы — приоритетный компактный ответ (напр. курсы валют, погода)
    infoboxes = data.get("infoboxes", [])
    answers = data.get("answers", [])

    lines = [f'### Результаты веб-поиска: "{query}"\n']
    total_chars = len(lines[0])

    # Включаем infobox если есть (обычно содержит прямой ответ)
    if infoboxes:
        box = infoboxes[0]
        box_content = box.get("content") or box.get("infobox") or ""
        if box_content:
            lines.append(f"**📌 Краткий ответ:** {box_content}\n")

    # Включаем прямой ответ если есть
    if answers:
        lines.append(f"**💡 Прямой ответ:** {answers[0]}\n")

    if not results and not infoboxes and not answers:
        return "🔍 Веб-поиск не вернул результатов."

    for i, r in enumerate(results[:num_results], 1):
        title = r.get("title") or "Без названия"
        url = r.get("url") or ""
        snippet = r.get("content") or r.get("text") or ""
        published = r.get("publishedDate") or ""

        # Обрезаем сниппет
        if len(snippet) > _MAX_SNIPPET_LEN:
            snippet = snippet[:_MAX_SNIPPET_LEN].rstrip() + "…"

        date_str = f" *(опубл. {published})*" if published else ""
        entry = f"**{i}. {title}**{date_str}\n🔗 {url}\n{snippet}\n"
        total_chars += len(entry)

        if total_chars > _MAX_TOTAL_CHARS:
            lines.append(f"*...и ещё {len(results) - i + 1} результатов (обрезано)*")
            break

        lines.append(entry)

    logger.info(f"[WebSearch] Запрос='{query}', результатов={len(results)}, отдано={i}")
    return "\n".join(lines)
