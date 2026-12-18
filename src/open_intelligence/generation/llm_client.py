"""Minimal Ollama chat client for answer generation (non-streaming)."""
import os
import time

import httpx

from open_intelligence import settings


class LLMError(RuntimeError):
    """Ollama is unreachable, the model is missing, or the call failed after retries."""


def get_config() -> dict:
    cfg = dict(settings.load_config()["generation"])
    cfg["ollama_url"] = os.getenv("OLLAMA_URL", cfg["ollama_url"]).rstrip("/")
    return cfg


def check_ready(cfg: dict) -> None:
    try:
        tags = httpx.get(f"{cfg['ollama_url']}/api/tags", timeout=10).json()
    except Exception as e:
        raise LLMError(f"Ollama is not reachable at {cfg['ollama_url']}: {e!r}") from e
    names = {m["name"] for m in tags.get("models", [])}
    if cfg["model"] not in names and f"{cfg['model']}:latest" not in names:
        raise LLMError(f"model {cfg['model']} is not pulled in Ollama (have: {sorted(names)})")


def chat(messages: list[dict], cfg: dict, attempts: int = 3) -> dict:
    """Returns {'text', 'model', 'prompt_tokens', 'answer_tokens', 'seconds'}."""
    body = {
        "model": cfg["model"], "messages": messages, "stream": False,
        "keep_alive": cfg.get("keep_alive", "30m"),  # keep the model in memory between questions
        "options": {"temperature": cfg["temperature"], "num_ctx": cfg["num_ctx"],
                    "num_predict": cfg["max_answer_tokens"]},
    }
    last = None
    for attempt in range(1, attempts + 1):
        start = time.time()
        try:
            response = httpx.post(f"{cfg['ollama_url']}/api/chat", json=body, timeout=cfg["timeout_s"])
            response.raise_for_status()
            data = response.json()
            return {"text": data["message"]["content"].strip(), "model": data.get("model", cfg["model"]),
                    "prompt_tokens": data.get("prompt_eval_count"), "answer_tokens": data.get("eval_count"),
                    "seconds": round(time.time() - start, 2)}
        except (httpx.HTTPError, KeyError, ValueError) as e:
            last = e
            if attempt < attempts:
                time.sleep(3 * attempt)
    raise LLMError(f"Ollama chat failed after {attempts} attempts: {last!r}")