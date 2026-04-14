"""
run_webui.py
─────────────────────────────────────────────────────────────
Загрузчик OpenWebUI с автоматической настройкой окружения.

Что делает:
1. Загружает FFmpeg/FFprobe (static-ffmpeg).
2. Подтягивает переменные из .env.
3. Накатывает UI overlay из ui/openwebui.
4. Патчит persistent config OpenWebUI в webui.db:
   - отключает Ollama
   - включает OpenAI-compatible провайдер MWS
5. Регистрирует pipe-функцию из src/pipeline_router.py в таблице function.
6. Запускает open-webui serve.
"""

import json
import importlib.util
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import static_ffmpeg
from dotenv import load_dotenv


def get_repo_root() -> Path:
    return Path(__file__).resolve().parent


def get_openwebui_package_dir() -> Path:
    spec = importlib.util.find_spec("open_webui")
    if spec is None or spec.origin is None:
        raise RuntimeError("open_webui package is not installed in the current Python environment.")
    return Path(spec.origin).resolve().parent


def ensure_openwebui_data_dir(package_data_dir: Path, data_dir: Path):
    data_dir.mkdir(parents=True, exist_ok=True)

    for subdir in ("cache", "uploads", "vector_db"):
        (data_dir / subdir).mkdir(parents=True, exist_ok=True)

    if package_data_dir.resolve() == data_dir.resolve():
        return

    seed_files = ("webui.db", "readme.txt")
    for file_name in seed_files:
        source = package_data_dir / file_name
        target = data_dir / file_name
        if source.exists() and not target.exists():
            shutil.copy2(source, target)


def get_openwebui_paths() -> tuple[Path, Path, Path]:
    openwebui_dir = get_openwebui_package_dir()
    static_dir = openwebui_dir / "static"
    package_data_dir = openwebui_dir / "data"
    data_dir = Path(os.environ.get("OPEN_WEBUI_DATA_DIR") or os.environ.get("DATA_DIR") or package_data_dir)
    ensure_openwebui_data_dir(package_data_dir, data_dir)
    db_path = data_dir / "webui.db"
    return openwebui_dir, static_dir, db_path


def get_openwebui_command() -> list[str]:
    candidates = [
        Path(sys.prefix) / "Scripts" / "open-webui.exe",
        Path(sys.prefix) / "Scripts" / "open-webui",
        Path(sys.prefix) / "bin" / "open-webui",
    ]

    for candidate in candidates:
        if candidate.exists():
            return [str(candidate), "serve"]

    open_webui_cli = shutil.which("open-webui")
    if open_webui_cli:
        return [open_webui_cli, "serve"]

    raise RuntimeError("open-webui CLI not found. Install the open-webui package first.")


def configure_openwebui_runtime_env():
    """
    Приводит env к той схеме путей, которую использует packaged open-webui.
    Без этого внутренние импорты OpenWebUI могут смотреть не в ту БД.
    """
    _, _, db_path = get_openwebui_paths()
    data_dir = db_path.parent

    os.environ["FROM_INIT_PY"] = "True"
    os.environ["DATA_DIR"] = str(data_dir)
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    os.environ["ENABLE_OLLAMA_API"] = "False"
    os.environ["BYPASS_MODEL_ACCESS_CONTROL"] = "True"


def apply_openwebui_ui_overlays():
    repo_root = get_repo_root()
    _, static_dir, _ = get_openwebui_paths()

    source_loader = repo_root / "ui" / "openwebui" / "loader.js"
    source_css = repo_root / "ui" / "openwebui" / "custom.css"

    target_loader = static_dir / "loader.js"
    target_css = static_dir / "custom.css"

    static_dir.mkdir(parents=True, exist_ok=True)

    if source_loader.exists():
        target_loader.write_bytes(source_loader.read_bytes())
        print(f"[SYSTEM] Applied loader overlay: {target_loader}")
    else:
        print(f"[WARNING] loader.js not found: {source_loader}")

    if source_css.exists():
        target_css.write_bytes(source_css.read_bytes())
        print(f"[SYSTEM] Applied custom.css overlay: {target_css}")
    else:
        print(f"[WARNING] custom.css not found: {source_css}")


def keep_openwebui_ui_overlays_fresh(process: subprocess.Popen):
    """
    В этой сборке open-webui при старте может занулять loader.js/custom.css.
    Поэтому докатываем overlay еще несколько раз после запуска процесса.
    """
    for _ in range(12):
        if process.poll() is not None:
            return
        time.sleep(1.5)
        try:
            apply_openwebui_ui_overlays()
        except Exception as e:
            print(f"[WARNING] Re-apply UI overlay failed: {e}")


def get_pipe_model_order() -> list[str]:
    """
    Возвращает порядок моделей ровно в том виде, как их объявляет Pipe.pipes().
    Это нужно, чтобы селектор OpenWebUI выглядел как раньше:
    только mws_router.* без примеси прямых backend-моделей.
    """
    pipe_path = get_repo_root() / "src" / "pipeline_router.py"
    if not pipe_path.exists():
        return ["mws_router.smart-router"]

    spec = importlib.util.spec_from_file_location("pipeline_router_local", pipe_path)
    if spec is None or spec.loader is None:
        return ["mws_router.smart-router"]

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    pipe_cls = getattr(module, "Pipe", None)
    if pipe_cls is None:
        return ["mws_router.smart-router"]

    pipe = pipe_cls()
    items = pipe.pipes() if callable(getattr(pipe, "pipes", None)) else []

    ordered_ids: list[str] = []
    for item in items:
        item_id = item.get("id") if isinstance(item, dict) else None
        if item_id:
            ordered_ids.append(f"mws_router.{item_id}")

    if "mws_router.smart-router" not in ordered_ids:
        ordered_ids.insert(0, "mws_router.smart-router")

    return ordered_ids


RAG_TEMPLATE = """User's file context:
<context>
{{CONTEXT}}
</context>

RULES:
1. If the current prompt explicitly asks about the file/document, use the <context>.
2. If the prompt is a continuation of the PREVIOUS conversation (e.g. discussing fruits, a general topic), COMPLETELY IGNORE the context and answer based on the chat history.
3. NEVER say "Based on the context" or mention that the context doesn't have the answer. Just answer naturally."""


def sync_openwebui_persistent_config():
    """
    Правит persistent config OpenWebUI напрямую в webui.db.
    Это нужно, потому что у этой инсталляции config из БД
    перетирает env-переменные для Ollama/OpenAI.
    """
    _, _, db_path = get_openwebui_paths()

    if not db_path.exists():
        raise RuntimeError(f"OpenWebUI DB not found: {db_path}")

    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.cursor()
        row = cur.execute("SELECT id, data FROM config ORDER BY id DESC LIMIT 1").fetchone()

        if row is None:
            config_id = None
            data = {"version": 0, "ui": {}}
        else:
            config_id = row[0]
            raw_data = row[1]
            data = json.loads(raw_data) if isinstance(raw_data, str) else raw_data

        if not isinstance(data, dict):
            data = {"version": 0, "ui": {}}

        data.setdefault("version", 0)
        data.setdefault("ui", {})
        data.setdefault("user", {})
        pipe_model_order = get_pipe_model_order()
        data["ui"]["prompt_suggestions"] = []
        data["ui"]["default_models"] = "mws_router.smart-router"
        data["ui"]["model_order_list"] = pipe_model_order

        data.setdefault("evaluation", {})
        data["evaluation"]["arena"] = {
            "enable": False,
            "models": [],
        }

        # RAG-шаблон: всегда перезаписываем, чтобы он не сбрасывался на дефолт
        data.setdefault("rag", {})
        data["rag"]["template"] = RAG_TEMPLATE

        current_openai = data.get("openai") if isinstance(data.get("openai"), dict) else {}
        current_openai_urls = current_openai.get("api_base_urls") or ["https://api.gpt.mws.ru/v1"]
        current_openai_keys = current_openai.get("api_keys") or [""]
        current_openai_configs = current_openai.get("api_configs") or {
            "0": {
                "enable": True,
                "tags": [],
                "prefix_id": "",
                "model_ids": [],
                "connection_type": "external",
                "auth_type": "bearer",
            }
        }

        mws_api_key = os.environ.get("MWS_API_KEY", "").strip() or current_openai_keys[0]
        mws_base_url = os.environ.get("MWS_BASE_URL", "").strip() or current_openai_urls[0]

        if not mws_api_key:
            raise RuntimeError(
                "MWS_API_KEY is missing. Create F:\\Hackathon\\task-repo-remote\\.env or keep a valid key in OpenWebUI config."
            )

        # Жестко отключаем Ollama
        data["ollama"] = {
            "enable": False,
            "base_urls": [],
            "api_configs": {},
        }

        # Храним MWS-конфиг в persistent config, но не показываем прямые backend-модели в UI.
        # Для пользователя source of truth — это pipe mws_router со своим ordered pipes().
        data["openai"] = {
            "enable": False,
            "api_base_urls": [mws_base_url],
            "api_keys": [mws_api_key],
            "api_configs": current_openai_configs,
        }

        # Product-mode настройки для обычного пользователя.
        # Админ останется админом, но новые/демо-пользователи будут user
        # и получат упрощенный интерфейс без workspace/valves/settings.
        data.setdefault("ui", {})
        data.setdefault("user", {})
        data["ui"].pop("default_user_role", None)
        data["user"].pop("permissions", None)
        payload = json.dumps(data, ensure_ascii=False)

        if config_id is None:
            cur.execute(
                "INSERT INTO config (data, version) VALUES (?, ?)",
                (payload, 0),
            )
        else:
            cur.execute(
                "UPDATE config SET data = ? WHERE id = ?",
                (payload, config_id),
            )

        conn.commit()
        print("[SYSTEM] Synced OpenWebUI persistent config in webui.db")
    finally:
        conn.close()


def sync_openwebui_pipe_function():
    """
    Регистрирует или обновляет pipe-функцию mws_router в таблице function.
    """
    configure_openwebui_runtime_env()

    from open_webui.models.functions import Functions, FunctionForm, FunctionMeta
    from open_webui.models.users import Users
    from open_webui.utils.plugin import load_function_module_by_id, replace_imports

    repo_root = get_repo_root()
    pipe_path = repo_root / "src" / "pipeline_router.py"

    if not pipe_path.exists():
        raise RuntimeError(f"pipeline_router.py not found: {pipe_path}")

    first_user = Users.get_first_user()
    user_id = first_user.id if first_user else "system"

    function_id = "mws_router"
    function_name = "MWS Router"

    raw_content = pipe_path.read_text(encoding="utf-8")
    content = replace_imports(raw_content)

    _, function_type, frontmatter = load_function_module_by_id(
        function_id,
        content=content,
    )

    if function_type != "pipe":
        raise RuntimeError(f"Expected pipe function, got: {function_type}")

    existing = Functions.get_function_by_id(function_id)
    meta = FunctionMeta(manifest=frontmatter or {})

    payload = {
        "name": function_name,
        "content": content,
        "meta": meta.model_dump(),
        "is_active": True,
        "is_global": True,
    }

    if existing is None:
        form = FunctionForm(
            id=function_id,
            name=function_name,
            content=content,
            meta=meta,
        )
        created = Functions.insert_new_function(
            user_id=user_id,
            type="pipe",
            form_data=form,
        )
        if created is None:
            raise RuntimeError("Failed to create mws_router in OpenWebUI function table")

        Functions.update_function_by_id(function_id, payload)
        print(f"[SYSTEM] Created OpenWebUI pipe function: {function_id}")
    else:
        Functions.update_function_by_id(function_id, payload)
        print(f"[SYSTEM] Updated OpenWebUI pipe function: {function_id}")


def wait_and_resync(process: subprocess.Popen, timeout: int = 120):
    """
    Ждёт появления webui.db (OpenWebUI завершит миграции),
    затем повторно синхронизирует конфиг и pipe-функцию.
    Нужно для первого Docker-запуска, когда volume пустой.
    """
    _, _, db_path = get_openwebui_paths()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if process.poll() is not None:
            return  # процесс уже завершился
        if db_path.exists() and db_path.stat().st_size > 0:
            break
        time.sleep(3)
    else:
        print("[WARNING] webui.db did not appear within timeout — skipping post-start resync.")
        return

    # Ещё немного ждём: OpenWebUI может держать DB открытой во время миграций
    time.sleep(5)
    if process.poll() is not None:
        return

    print("[SYSTEM] Post-start resync: syncing config and pipe function...")
    try:
        sync_openwebui_persistent_config()
    except Exception as e:
        print(f"[ERROR] Post-start config sync failed: {e}")
    try:
        sync_openwebui_pipe_function()
    except Exception as e:
        print(f"[ERROR] Post-start pipe sync failed: {e}")
    try:
        apply_openwebui_ui_overlays()
    except Exception as e:
        print(f"[ERROR] Post-start UI overlay failed: {e}")
    print("[SYSTEM] Post-start resync complete.")


def main():
    print("--- Intelligent AI Workspace Runner ---")

    print("[SYSTEM] Checking FFmpeg/FFprobe (static-ffmpeg)...")
    try:
        static_ffmpeg.add_paths()
        print("[SYSTEM] FFmpeg is ready.")
    except Exception as e:
        print(f"[ERROR] FFmpeg setup failed: {e}")

    env_path = get_repo_root() / ".env"
    if env_path.exists():
        load_dotenv(env_path)
        print(f"[SYSTEM] Environment variables loaded from {env_path}")
    elif os.environ.get("MWS_API_KEY"):
        print("[SYSTEM] Running in Docker/shell — using environment variables.")
    else:
        print("[WARNING] .env file not found and MWS_API_KEY is not set.")

    configure_openwebui_runtime_env()

    try:
        apply_openwebui_ui_overlays()
    except Exception as e:
        print(f"[ERROR] Failed to apply OpenWebUI UI overlays: {e}")

    try:
        sync_openwebui_persistent_config()
    except Exception as e:
        print(f"[ERROR] Failed to sync OpenWebUI persistent config: {e}")

    try:
        sync_openwebui_pipe_function()
    except Exception as e:
        print(f"[ERROR] Failed to sync OpenWebUI pipe function: {e}")

    print("[SYSTEM] Starting OpenWebUI serve...")

    cmd = get_openwebui_command()

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    env["HTTP_PROXY"] = ""
    env["HTTPS_PROXY"] = ""
    env["http_proxy"] = ""
    env["https_proxy"] = ""
    env["BYPASS_MODEL_ACCESS_CONTROL"] = "True"
    env["FROM_INIT_PY"] = "True"
    _, _, db_path = get_openwebui_paths()
    env["DATA_DIR"] = str(db_path.parent)
    env["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    env["ENABLE_OLLAMA_API"] = "False"

    # Автосинхронизация MWS-ключей с OpenWebUI runtime, чтобы не держать
    # отдельные ручные настройки в UI для текста/аудио.
    mws_key = env.get("MWS_API_KEY")
    mws_url = env.get("MWS_BASE_URL", "https://api.gpt.mws.ru/v1")
    if mws_key:
        env["OPENAI_API_KEY"] = mws_key
        env["OPENAI_API_BASE_URL"] = mws_url
        env["AUDIO_STT_OPENAI_API_KEY"] = mws_key
        env["AUDIO_STT_OPENAI_API_BASE_URL"] = mws_url
        env["AUDIO_OPENAI_API_KEY"] = mws_key
        env["AUDIO_OPENAI_API_BASE_URL"] = mws_url
    try:
        process = subprocess.Popen(cmd, env=env)
        threading.Thread(
            target=keep_openwebui_ui_overlays_fresh,
            args=(process,),
            daemon=True,
        ).start()
        threading.Thread(
            target=wait_and_resync,
            args=(process,),
            daemon=True,
        ).start()
        process.wait()
        if process.returncode != 0:
            raise subprocess.CalledProcessError(process.returncode, cmd)
    except KeyboardInterrupt:
        print("\n[STOP] Server stopped by user.")
    except subprocess.CalledProcessError as e:
        print(f"\n[ERROR] OpenWebUI failed: {e}")
    except Exception as e:
        print(f"\n[ERROR] Unexpected error: {e}")


if __name__ == "__main__":
    main()
