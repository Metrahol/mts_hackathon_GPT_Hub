"""
main.py
─────────────────────────────────────────────────────────────
Демонстрационная точка входа (PoC) для Intelligent AI Workspace.
"""

from __future__ import annotations

import asyncio
import os
import sys
import io

# Настройка UTF-8 для корректного отображения кириллицы в терминале Windows
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')
    sys.stdin = io.TextIOWrapper(sys.stdin.buffer, encoding='utf-8')

# Добавляем корень проекта в путь поиска модулей
sys.path.insert(0, os.path.dirname(__file__))

from src.agents.orchestrator import WorkspaceOrchestrator
from src.core.models import ChatRequest, Message, Role
from src.core.mws_client import MWSClient
from src.storage.chroma_store import ChromaMemoryStore

# Фиксированный ID пользователя для демо
DEMO_USER_ID = "demo-user-001"

WELCOME_BANNER = """
============================================================
       Intelligent AI Workspace -- Демо CLI
  Модели: mts-anya | bge-m3 | cotype-preview-32k
  Память: ChromaDB (локально) | Гибридный поиск
  
  Команды:
  'exit' или 'quit' — выход
  'memory' — показать сохраненные факты
  'reset' — очистить память
============================================================
"""


async def show_memory(store: ChromaMemoryStore) -> None:
    """Выводит все сохраненные факты для демо-пользователя."""
    result = store._collection.get(where={"user_id": DEMO_USER_ID})
    docs = result.get("documents", [])
    metas = result.get("metadatas", [])
    if not docs:
        print("\n[Память] Фактов пока не сохранено.\n")
        return
    print(f"\n[Память] Сохранено фактов: {len(docs)} для пользователя '{DEMO_USER_ID}':")
    for i, (doc, meta) in enumerate(zip(docs, metas), 1):
        print(f"  {i}. [{meta.get('category', 'general').upper()}] {doc}")
    print()


async def main() -> None:
    print(WELCOME_BANNER)

    store = ChromaMemoryStore()
    conversation_history: list[Message] = []

    async with MWSClient() as client:
        orchestrator = WorkspaceOrchestrator(client=client, store=store)

        while True:
            try:
                print("Вы: ", end="", flush=True)
                line = sys.stdin.buffer.readline()
                if not line: break
                user_input = line.decode('utf-8', errors='replace').strip()
            except (EOFError, KeyboardInterrupt):
                print("\n\nДо свидания! 👋")
                break

            if not user_input: continue

            lowered = user_input.lower()
            if lowered in {"quit", "exit"}:
                print("До свидания! 👋")
                break

            if lowered == "memory":
                await show_memory(store)
                continue

            if lowered in {"reset", "clear"}:
                confirm = input("Вы уверены, что хотите ОЧИСТИТЬ всю память? (y/n): ").lower()
                if confirm == 'y':
                    store.delete_all_user_facts(DEMO_USER_ID)
                    print("\n[Система] Долгосрочная память успешно очищена.\n")
                continue

            conversation_history.append(Message(role=Role.USER, content=user_input))

            request = ChatRequest(user_id=DEMO_USER_ID, messages=conversation_history)

            print("\n🤔 [Обработка…]", flush=True)

            response = await orchestrator.process(request)

            print(f"\n[Интент: {response.intent.value} | "
                  f"Задержка: {response.latency_ms:.0f}ms | "
                  f"Фактрв в промпте: {len(response.facts_injected)}]")
            print(f"\nАссистент: {response.content}")
            print()

            conversation_history.append(Message(role=Role.ASSISTANT, content=response.content))

            if len(conversation_history) > 20:
                conversation_history = conversation_history[-20:]


if __name__ == "__main__":
    asyncio.run(main())
