"""Call the local Ollama API. No hosted model is ever used."""

import base64
import json
import urllib.request
from collections.abc import Callable

DEFAULT_URL = "http://localhost:11434"
DEFAULT_MODEL = "qwen3.5:9b"
KEEP_ALIVE = "30m"  # first load takes 20-70 s; keep the model loaded for the batch

Transport = Callable[[str, dict, float], dict]


def _http_post(url: str, payload: dict, timeout: float) -> dict:
    req = urllib.request.Request(
        url, json.dumps(payload).encode(), {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (local Ollama URL)
        return json.loads(resp.read())


def fetch_image_b64(url: str, timeout: float = 20) -> str | None:
    """Download the photo and return it base64 encoded, or None when it cannot be read."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310
            return base64.b64encode(resp.read()).decode()
    except Exception:  # noqa: BLE001 - a missing photo must not stop text-only tagging
        return None


class OllamaClient:
    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_URL,
        transport: Transport = _http_post,
        timeout: float = 180,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._post = transport
        self.timeout = timeout

    def tag(self, prompt: str, image_b64: str | None = None, think: bool = False) -> dict:
        """Ask for JSON. Thinking is off unless asked: ~3 s a product against ~22 s.

        Do not pass a schema in `format` for qwen3.5:9b with thinking off: it ignores it.
        The schema is in the prompt and format is plain "json"."""
        message: dict = {"role": "user", "content": prompt}
        if image_b64:
            message["images"] = [image_b64]
        payload = {
            "model": self.model,
            "messages": [message],
            "stream": False,
            "format": "json",
            "think": think,
            "keep_alive": KEEP_ALIVE,
            "options": {"temperature": 0},
        }
        resp = self._post(f"{self.base_url}/api/chat", payload, self.timeout)
        content = resp.get("message", {}).get("content", "")
        return json.loads(content)  # ValueError (JSONDecodeError) on bad JSON

    def is_up(self) -> bool:
        try:
            self._post(
                f"{self.base_url}/api/chat",
                {"model": self.model, "messages": [], "keep_alive": KEEP_ALIVE},
                60,
            )
            return True
        except Exception:  # noqa: BLE001
            return False
