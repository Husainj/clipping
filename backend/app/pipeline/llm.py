"""Provider-agnostic "give me JSON" LLM client.

Providers (CLIPPER_LLM_PROVIDER):
  - ollama             local models (default: qwen3:14b)
  - gemini             Google Gemini API (GEMINI_API_KEY)
  - openai_compatible  any /chat/completions endpoint: Groq, OpenRouter, LM Studio, vLLM ...
  - groq               preset of openai_compatible for Groq (GROQ_API_KEY)

complete_json() uses the configured provider unless a call passes provider=/model= (the
YouTube title writer uses its own, usually stronger, model). images= (JPEG bytes) are only
sent to Gemini; other providers get the text alone.
"""

from __future__ import annotations

import base64
import json
import re
import time
from typing import Any

import httpx

from ..config import settings
from .common import PipelineError


class LLMError(Exception):
    pass


def _extract_json(text: str) -> Any:
    text = text.strip()
    # strip <think>...</think> blocks some reasoning models emit
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            return json.loads(text[start : end + 1])
        raise


def _ollama(system: str, user: str, schema: dict[str, Any], model: str, images: list[bytes]) -> str:
    body = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "stream": False,
        "format": schema,
        "think": False,
        "options": {"num_ctx": settings.ollama_num_ctx, "temperature": 0.3},
    }
    try:
        r = httpx.post(f"{settings.ollama_url}/api/chat", json=body, timeout=settings.llm_timeout_s)
    except httpx.ConnectError as e:
        raise PipelineError(
            f"Cannot reach Ollama at {settings.ollama_url}. Start it with `ollama serve`."
        ) from e
    if r.status_code == 404:
        raise PipelineError(f"Ollama model '{model}' not found. Run `ollama pull {model}`.")
    if r.status_code >= 400 and "think" in r.text.lower():
        # model doesn't support the think flag - retry without it
        body.pop("think")
        r = httpx.post(f"{settings.ollama_url}/api/chat", json=body, timeout=settings.llm_timeout_s)
    r.raise_for_status()
    return r.json()["message"]["content"]


def _gemini(system: str, user: str, schema: dict[str, Any], model: str, images: list[bytes]) -> str:
    if not settings.gemini_api_key:
        raise PipelineError("GEMINI_API_KEY is not set. Add it to the .env file and restart Clipper.")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    parts: list[dict[str, Any]] = [{"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(img).decode()}}
                                   for img in images]
    parts.append({"text": user})
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.3},
    }
    # Busy/rate-limited (429/500/503) is usually over within seconds: wait and try again.
    for wait in (3, 8, 20, 0):
        r = httpx.post(url, json=body, headers={"x-goog-api-key": settings.gemini_api_key}, timeout=settings.llm_timeout_s)
        if r.status_code not in (429, 500, 503) or not wait:
            break
        time.sleep(wait)
    if r.status_code == 404:  # retrying won't help
        raise PipelineError(f"Gemini model '{model}' isn't available to your API key. Set CLIPPER_META_MODEL "
                            "(or CLIPPER_LLM_MODEL) in .env to one it offers, e.g. gemini-flash-latest.")
    if r.status_code in (401, 403):
        raise PipelineError("Gemini rejected the API key. Check GEMINI_API_KEY in .env, then restart Clipper.")
    if r.status_code in (429, 503):
        raise LLMError("Gemini is overloaded or rate-limited right now (Google's side). Wait a minute.")
    if r.status_code >= 400:
        raise LLMError(f"Gemini error {r.status_code}: {r.text[:300]}")
    data = r.json()
    try:
        return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
    except (KeyError, IndexError) as e:
        raise LLMError(f"Unexpected Gemini response: {str(data)[:300]}") from e


def _chat_completions(base_url: str, api_key: str, system: str, user: str, model: str) -> str:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    body = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_object"},
        "temperature": 0.3,
    }
    r = httpx.post(base_url.rstrip("/") + "/chat/completions", json=body, headers=headers,
                   timeout=settings.llm_timeout_s)
    if r.status_code >= 400:
        raise LLMError(f"LLM API error {r.status_code}: {r.text[:300]}")
    return r.json()["choices"][0]["message"]["content"]


def _openai_compatible(system: str, user: str, schema: dict[str, Any], model: str, images: list[bytes]) -> str:
    if not settings.openai_base_url:
        raise PipelineError("OPENAI_COMPAT_BASE_URL is not set.")
    return _chat_completions(settings.openai_base_url, settings.openai_api_key, system, user, model)


GROQ_BASE_URL = "https://api.groq.com/openai/v1"


def _groq(system: str, user: str, schema: dict[str, Any], model: str, images: list[bytes]) -> str:
    key = settings.groq_api_key or (settings.openai_api_key if "groq.com" in settings.openai_base_url else "")
    if not key:
        raise PipelineError("GROQ_API_KEY is not set. Add it to the .env file and restart Clipper.")
    return _chat_completions(GROQ_BASE_URL, key, system, user, model)


_PROVIDERS = {"ollama": _ollama, "gemini": _gemini, "openai_compatible": _openai_compatible, "groq": _groq}
# "gemini-flash-latest" always points at Google's current Flash model, so retired versions never break us.
DEFAULT_MODELS = {"gemini": "gemini-flash-latest", "groq": "llama-3.3-70b-versatile"}


def complete_json(system: str, user: str, schema: dict[str, Any], retries: int = 2, *,
                  provider: str | None = None, model: str | None = None,
                  images: list[bytes] | None = None) -> dict[str, Any]:
    """Ask a model for a JSON object matching `schema` (the configured one unless overridden)."""
    provider = provider or settings.llm_provider
    try:
        call = _PROVIDERS[provider]
    except KeyError as e:
        raise PipelineError(f"Unknown LLM provider: {provider}") from e
    if not model:
        model = settings.llm_model if provider == settings.llm_provider else DEFAULT_MODELS.get(provider, settings.llm_model)

    # Always describe the schema in the prompt too: not every provider enforces it.
    user_full = f"{user}\n\nRespond with ONLY a JSON object matching this JSON schema:\n{json.dumps(schema)}"
    last_err: Exception | None = None
    for _ in range(retries + 1):
        try:
            data = _extract_json(call(system, user_full, schema, model, images or []))
            if isinstance(data, dict):
                return data
            last_err = LLMError("Model returned JSON that is not an object")
        except (json.JSONDecodeError, LLMError, httpx.HTTPError) as e:
            last_err = e
    raise LLMError(f"LLM failed to return valid JSON: {last_err}")
