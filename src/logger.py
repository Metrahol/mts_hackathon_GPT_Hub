"""
src/logger.py
─────────────────────────────────────────────────────────────
Единый экземпляр логгера Loguru для всего проекта.
Используйте `log` из этого модуля вместо создания новых объектов Logger.
"""

import sys
from loguru import logger
from src.config import get_settings

_settings = get_settings()

# Удаляем стандартный обработчик и настраиваем свой
logger.remove()
logger.add(
    sys.stderr,
    level=_settings.log_level,
    format=(
        "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
        "<level>{level: <8}</level> | "
        "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> — "
        "<level>{message}</level>"
    ),
    colorize=True,
    backtrace=True,
    diagnose=True,
)

# Дублируем логи в файл для отладки
logger.add(
    "logs/workspace.log",
    level="INFO",
    rotation="10 MB",
    retention="7 days",
    compression="gz",
    serialize=False,
)

log = logger
