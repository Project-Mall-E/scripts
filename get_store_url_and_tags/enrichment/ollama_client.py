"""Call the local Ollama API. No hosted model is ever used."""

import base64
import json
import re
import urllib.request
from collections.abc import Callable

from .safe_download import check_url, download

DEFAULT_URL = "http://localhost:11434"
DEFAULT_MODEL = "qwen3.5:9b"
KEEP_ALIVE = "30m"  # first load takes 20-70 s; keep the model loaded for the batch

# With thinking off, qwen3.5 ignores format "json" and can put the answer in a Markdown code block.
_CODE_BLOCK = re.compile(r"\s*```(?:json)?\s*(.*?)\s*```\s*", re.DOTALL)
STAT_KEYS = ("done_reason", "eval_count", "prompt_eval_count")

Transport = Callable[[str, dict, float], dict]


class ModelAnswerError(ValueError):
    """The model sent no answer that can be read as JSON."""


class ModelTimeoutError(TimeoutError):
    """The model did not answer in the time allowed."""


def _http_post(url: str, payload: dict, timeout: float) -> dict:
    req = urllib.request.Request(
        url, json.dumps(payload).encode(), {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (local Ollama URL)
        return json.loads(resp.read())


def fetch_image_b64(url: str, timeout: float = 20) -> str | None:
    """Download the photo and return it base64 encoded, or None when it cannot be read."""
    try:
        check_url(url)
        data = download(urllib.request.Request(url), timeout)
        return base64.b64encode(data).decode()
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

    def tag(
        self,
        prompt: str,
        image_b64: str | None = None,
        think: bool = False,
        timeout: float | None = None,
        stats: dict | None = None,
    ) -> dict:
        """Ask for JSON. Thinking is off unless asked: ~3 s a product against ~22 s.

        Do not pass a schema in `format` for qwen3.5:9b with thinking off: it ignores it.
        The schema is in the prompt and format is plain "json".
        `stats` receives Ollama's done_reason and token counts, also when the answer is bad."""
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
        limit = self.timeout if timeout is None else timeout
        try:
            resp = self._post(f"{self.base_url}/api/chat", payload, limit)
        except TimeoutError as exc:
            raise ModelTimeoutError(f"the model did not answer within {limit:.0f} s") from exc
        if stats is not None:
            stats.update({k: resp[k] for k in STAT_KEYS if k in resp})
        content = (resp.get("message", {}).get("content") or "").strip()
        if not content:
            raise ModelAnswerError("the model gave an empty answer")
        block = _CODE_BLOCK.fullmatch(content)
        try:
            return json.loads(block.group(1) if block else content)
        except json.JSONDecodeError as exc:
            cut = resp.get("done_reason") == "length"
            raise ModelAnswerError(
                "the model's answer was cut off" if cut else "the model's answer is not JSON"
            ) from exc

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
