# MWS Intelligent AI Workspace

> **Hackathon project** — Полнофункциональный интеллектуальный ассистент на базе MWS GPT с веб-интерфейсом, долгосрочной памятью, веб-поиском и генерацией контента.

---

## 🏗 Структура проекта

```
src/
├── config.py               # Типизированные настройки из .env (pydantic-settings)
├── logger.py               # Глобальный логгер (Loguru)
│
├── core/                   # ── Ядро ──
│   ├── models.py           # Pydantic-модели: интенты, сообщения, факты, ответы
│   └── mws_client.py       # Клиент MWS GPT: чат, стриминг, эмбеддинги
│
├── agents/                 # ── AI-агенты ──
│   ├── router.py           # Роутер интентов (17+ типов запросов)
│   ├── memory_agent.py     # Долгосрочная память (FactExtractor + ContextInjector)
│   └── orchestrator.py     # Главный оркестратор: собирает всё вместе
│
├── storage/
│   └── chroma_store.py     # ChromaDB — векторное хранилище памяти
│
├── tools/                  # ── Инструменты ──
│   ├── web_search.py       # Веб-поиск через SearXNG
│   ├── page_reader.py      # Чтение и парсинг веб-страниц
│   └── deep_research.py    # Многошаговое глубокое исследование
│
└── pipeline_router.py      # Адаптер для OpenWebUI (точка входа в продакшене)

ui/
└── openwebui/
    └── loader.js           # UI overlay: редизайн интерфейса, Deep Research кнопка

searxng/
└── settings.yml            # Конфиг self-hosted поисковика (Google/Bing/DDG/Yandex)

run_webui.py                # Запуск с авто-настройкой окружения и Docker-совместимостью
docker-compose.yml          # Docker: app + SearXNG
Dockerfile                  # Образ приложения
```

---

## 🚀 Быстрый старт

### Вариант 1 — Docker (рекомендуется)

```bash
# 1. Скопируй .env.example → .env и вставь ключ
cp .env.example .env

# 2. Собери и запусти
docker compose up --build
```

Открывай `http://localhost:8080` — OpenWebUI поднимется автоматически.

### Вариант 2 — Локально

```bash
python -m venv .venv
.venv\Scripts\activate       # Windows
source .venv/bin/activate    # Linux/macOS
pip install -r requirements.txt
```

```bash
# .env с ключом
MWS_API_KEY=ваш_ключ_здесь
MWS_BASE_URL=https://api.gpt.mws.ru/v1
```

```bash
python run_webui.py
```

---

## 🧠 Как работает система

```
Пользователь (OpenWebUI)
        │
        ▼
pipeline_router.py          ← Адаптер OpenWebUI (текст, картинки, PDF, аудио)
        │
        ▼
orchestrator.py
  ├─ [быстрый путь]   Системные задачи → модель напрямую
  ├─ memory_agent     Достаём факты о пользователе из ChromaDB
  ├─ router.py        Классифицируем запрос (17+ интентов)
  ├─ tools            Запускаем нужный инструмент (поиск / парсинг / research)
  └─ mws_client       Генерируем ответ (текст / vision / стриминг)
       │
       └─ [фон]  FactExtractor сохраняет новые факты в ChromaDB
```

---

## ✅ Поддерживаемые сценарии

| Тип запроса | Что делает система |
|---|---|
| **Текст** | Отвечает с учётом долгосрочной памяти пользователя |
| **Изображение** | Автоматически переключается на vision-модель |
| **Аудио** | Транскрибирует и обрабатывает речь |
| **PDF / CSV / DOCX** | RAG-анализ файла, определяет целевой файл при наличии нескольких |
| **Веб-поиск** | Ищет через SearXNG (Google, Bing, DuckDuckGo, Yandex) |
| **Парсинг страницы** | Читает URL и отвечает по содержимому |
| **Deep Research** | Многошаговый сбор данных из нескольких источников + синтез |
| **Генерация изображений** | Создаёт изображения через MWS API |
| **Презентация (PPTX/PDF)** | Генерирует слайды по теме с загрузкой файла |
| **Документ (DOCX/PDF)** | Генерирует структурированный документ по главам |
| **Диаграмма** | Рисует схемы в Mermaid (flowchart, sequence, class и др.) |

---

## 🐳 Docker-инфраструктура

```yaml
services:
  app:      # OpenWebUI + наш пайплайн (порт 8080)
  searxng:  # Self-hosted поисковик (внутренняя сеть)

volumes:
  openwebui_data:  # БД и настройки OpenWebUI (переживает rebuild)
  chroma_data:     # Векторная память (переживает rebuild)
```

При каждом старте `run_webui.py` автоматически:
- Синхронизирует конфиг OpenWebUI (модели, RAG-шаблон)
- Регистрирует pipe-функцию `mws_router`
- Применяет UI overlay

---

## ⚖️ Ключевые архитектурные решения

| Решение | Зачем |
|---|---|
| **CoT reasoning-модель для роутинга** | Точность классификации >99% |
| **bge-m3 для эмбеддингов** | Нативная MWS-модель, хорошо работает с русским |
| **Vision Lock в оркестраторе** | Гарантирует переключение на vision-модель при наличии картинок |
| **RAG target file detection** | Определяет нужный файл при нескольких загруженных, не смешивает источники |
| **SearXNG self-hosted** | Независимый поиск без API-ключей, поддержка 4 поисковиков |
| **Фоновое извлечение фактов** | `asyncio.create_task` — память обновляется не блокируя ответ |
| **Persistent volumes** | Память и настройки переживают `docker compose up --build` |

---

## 🛠 Как добавить свою фичу

1. Реализуй логику в `src/tools/your_tool.py`
2. Добавь вызов в `WorkspaceOrchestrator._execute_tools()` в `orchestrator.py`
3. Зарегистрируй интент в роутере (`router.py`, раздел `AVAILABLE TOOLS`)

> Все базовые промпты написаны **на английском** — так модели дают более стабильный результат и точнее следуют формату JSON.
