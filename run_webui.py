"""
run_webui.py
─────────────────────────────────────────────────────────────
Загрузчик OpenWebUI с автоматической настройкой окружения.
Автоматически:
  1. Загружает FFmpeg/FFprobe (через static-ffmpeg).
  2. Подтягивает переменные из .env.
  3. Запускает 'open-webui serve'.
"""

import os
import sys
import subprocess
from dotenv import load_dotenv
import static_ffmpeg

def main():
    print("--- Intelligent AI Workspace Runner ---")
    
    # 1. Загружаем FFmpeg/FFprobe в PATH текущего процесса
    # При первом запуске это скачает необходимые бинарники.
    print("[SYSTEM] Checking FFmpeg/FFprobe (static-ffmpeg)...")
    try:
        static_ffmpeg.add_paths()
        print("[SYSTEM] FFmpeg is ready.")
    except Exception as e:
        print(f"[ERROR] FFmpeg setup failed: {e}")
        # Продолжаем, вдруг он уже есть в системе

    # 2. Загружаем переменные из .env
    env_path = os.path.join(os.path.dirname(__file__), '.env')
    if os.path.exists(env_path):
        load_dotenv(env_path)
        print(f"[SYSTEM] Environment variables loaded from {env_path}")
    else:
        print("[WARNING] .env file not found. Using system environment.")

    # 3. Запускаем OpenWebUI
    print("[SYSTEM] Starting OpenWebUI serve...")
    
    # Собираем команду
    # На Windows исполняемый файл находится в Scripts/open-webui.exe
    webui_exe = os.path.join(sys.prefix, "Scripts", "open-webui.exe")
    if not os.path.exists(webui_exe):
        # Попробуем просто имя команды, если путь не найден
        webui_exe = "open-webui"
        
    cmd = [webui_exe, "serve"]
    
    # Устанавливаем кодировку UTF-8
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    
    # АВТО-СИНХРОНИЗАЦИЯ КЛЮЧЕЙ ДЛЯ OPENWEBUI
    # Чтобы пользователю не нужно было править .env в 10 местах
    mws_key = env.get("MWS_API_KEY")
    mws_url = env.get("MWS_BASE_URL", "https://api.gpt.mws.ru/v1")
    
    if mws_key:
        env["OPENAI_API_KEY"] = mws_key
        env["AUDIO_STT_OPENAI_API_KEY"] = mws_key
        env["AUDIO_STT_OPENAI_API_BASE_URL"] = mws_url
        env["OPENAI_API_BASE_URL"] = mws_url
        # Дополнительно для новых версий OpenWebUI
        env["AUDIO_OPENAI_API_KEY"] = mws_key
        env["AUDIO_OPENAI_API_BASE_URL"] = mws_url
    
    try:
        # Запускаем и пробрасываем вывод в текущую консоль
        subprocess.run(cmd, check=True, env=env)
    except KeyboardInterrupt:
        print("\n[STOP] Server stopped by user.")
    except subprocess.CalledProcessError as e:
        print(f"\n[ERROR] OpenWebUI failed: {e}")
    except Exception as e:
        print(f"\n[ERROR] Unexpected error: {e}")


if __name__ == "__main__":
    main()
