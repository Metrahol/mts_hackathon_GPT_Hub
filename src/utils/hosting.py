import os
import base64
import httpx
import asyncio
from loguru import logger
from typing import Optional, Dict

class MultiHostUploader:
    """
    Simplified uploader: Litterbox, Transfer.sh, and Base64 fallback.
    Aggressive 15s timeout to prevent UI freezing.
    """

    HOSTS = [
        {
            "name": "litterbox",
            "url": "https://litterbox.catbox.moe/resources/internals/api.php",
            "file_key": "fileToUpload",
            "extra_data": {"reqtype": "fileupload", "time": "1h"},
            "link_transform": lambda r: r.strip() if isinstance(r, str) and "https://" in r else ""
        },
        {
            "name": "transfer.sh",
            "url": "https://transfer.sh",
            "method": "PUT",
            "link_transform": lambda r: r.strip() if isinstance(r, str) and "https://" in r else ""
        }
    ]

    @staticmethod
    async def upload(file_path: str, mime_type: str) -> Dict[str, str]:
        """
        Tries to upload with 15s timeout.
        """
        filename = os.path.basename(file_path)
        headers = { "User-Agent": "curl/7.81.0" }
        
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, headers=headers, verify=False) as client:
            for host in MultiHostUploader.HOSTS:
                try:
                    logger.info(f"[Uploader] Trying {host['name']}...")
                    url = host["url"]
                    if host.get("method") == "PUT":
                        # Transfer.sh format: PUT https://transfer.sh/filename
                        target_url = f"{url.rstrip('/')}/{filename}"
                        with open(file_path, "rb") as f:
                            resp = await client.put(target_url, content=f.read())
                    else:
                        with open(file_path, "rb") as f:
                            files = {host["file_key"]: (filename, f, mime_type)}
                            data = host.get("extra_data", {})
                            resp = await client.post(url, files=files, data=data)

                    if resp.status_code in (200, 201):
                        link = host["link_transform"](resp.text)
                        if link:
                            logger.info(f"[Uploader] SUCCESS on {host['name']}: {link}")
                            return {"url": link, "host": host["name"], "is_base64": False}
                    
                    logger.warning(f"[Uploader] {host['name']} failed status {resp.status_code}")
                except Exception as e:
                    logger.warning(f"[Uploader] {host['name']} error: {type(e).__name__}")

        # FINAL FALLBACK
        logger.info("[Uploader] All external hosts failed. Using Base64 fallback.")
        with open(file_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
            return {"url": f"data:{mime_type};base64,{b64}", "host": "local_memory", "is_base64": True}

    @staticmethod
    def get_ux_tip(upload_result: Dict[str, str]) -> str:
        if upload_result.get("is_base64"):
            return "\n\n*💡 Если файл не скачивается при клике, нажмите правой кнопкой мыши на ссылку выше и выберите **'Сохранить ссылку как...'**.*"
        return ""
