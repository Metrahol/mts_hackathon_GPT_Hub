# MWS Intelligent AI Workspace

> **Hackathon project** — Современный бэкенд для интеллектуального ассистента на базе MWS GPT.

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
│   ├── router.py           # Роутер интентов (TEXT / IMAGE / FILE_ANALYSIS)
│   ├── memory_agent.py     # Долгосрочная память (FactExtractor + ContextInjector)
│   └── orchestrator.py     # Главный оркестратор: собирает всё вместе
│
├── storage/
│   └── chroma_store.py     # ChromaDB — векторное хранилище памяти
│
├── tools/                  # ── Заготовки под инструменты (TODO) ──
│   ├── web_search.py       # TODO: веб-поиск
│   ├── page_reader.py      # TODO: чтение страниц
│   └── deep_research.py    # TODO: глубокое многошаговое исследование
│
└── pipeline_router.py      # Адаптер для OpenWebUI (точка входа в продакшене)

scratch/
└── example_usage.py        # Минимальный рабочий пример — начни отсюда

main.py                     # Интерактивный CLI для быстрой проверки
```

---

## 🚀 Быстрый старт

### 1. Установка

```bash
python -m venv .venv
.venv\Scripts\activate       # Windows
source .venv/bin/activate    # Linux/macOS
pip install -r requirements.txt
```

### 2. Настройка `.env`

```bash
MWS_API_KEY=ваш_ключ_здесь
MWS_BASE_URL=https://api.gpt.mws.ru/v1
```

### 3. Запуск

```bash
# Интерактивный CLI с памятью
python main.py

# Рекомендуемый запуск OpenWebUI (с автозагрузкой .env и FFmpeg)
python run_webui.py
```

---

## 🧠 Как работает система

```
Пользователь
     │
     ▼
pipeline_router.py          ← Адаптер OpenWebUI (обрабатывает: текст, картинки, PDF)
     │
     ▼
orchestrator.py
  ├─ [быстрый путь]   Системные задачи (заголовки и т.д.) → модель напрямую
  ├─ memory_agent     Достаём факты о пользователе из ChromaDB
  ├─ router.py        Классифицируем запрос: TEXT / IMAGE / FILE_ANALYSIS
  ├─ [tool_context]   Для FILE_ANALYSIS — вставляем текст файла в промпт
  └─ mws_client       Генерируем ответ (текст → основная модель, фото → vision)
       │
       └─ [фон]  FactExtractor сохраняет новые факты в ChromaDB
```

### Поддерживаемые сценарии

| Тип | Что делает система |
|---|---|
| **Текст** | Отвечает с учётом долгосрочной памяти |
| **Изображение** | Автоматически переключается на vision-модель |
| **PDF / TXT** | Извлекает текст файла и передаёт в контекст промпта |

---

## 🛠 Как добавить свою фичу

### Добавить инструмент (например, поиск)

1. Реализуй логику в `src/tools/web_search.py` (там уже есть заготовка с TODO).
2. Добавь его вызов в `WorkspaceOrchestrator._execute_tools()` в `orchestrator.py`.
3. Зарегистрируй имя инструмента в промпте роутера (`router.py`, раздел `AVAILABLE TOOLS`).

### Важно про системные промпты

Все базовые промпты (`_BASE_SYSTEM_PROMPT`, `_ROUTER_SYSTEM_PROMPT`, `_FACT_EXTRACTION_SYSTEM`) написаны **на английском языке**. Это намеренно — так модели дают более стабильный результат и точнее следуют формату JSON. Не переводи их без крайней необходимости.

---

## ⚖️ Ключевые архитектурные решения

| Решение | Зачем |
|---|---|
| **CoT reasoning-модель для роутинга** | Точность классификации >99% |
| **bge-m3 для эмбеддингов** | Нативная MWS-модель, хорошо работает с русским |
| **Vision Lock в оркестраторе** | Гарантирует переключение на vision-модель при наличии картинок |
| **file_context через metadata** | Изолирует RAG-контекст файлов от истории сообщений |
| **Фоновое извлечение фактов** | `asyncio.create_task` — память обновляется не блокируя ответ |
