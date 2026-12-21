"""LLM provider adapter (SRS Appendix B: local and approved cloud providers are switchable).

Providers: ``ollama`` (default, local), ``openai`` (or any OpenAI-compatible server), ``anthropic``,
and ``none`` (no model: the agent runs in rule-based mode). All calls go through ``LLMClient``
so the graph never depends on a vendor SDK, and every call is metered for budgets and tracing.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx

from ..core.config import get_settings

Message = dict[str, str]  # {"role": "system"|"user"|"assistant", "content": str}


class LLMError(Exception):
    """The model could not be reached or returned something unusable."""


@dataclass
class LLMResult:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0
    model: str = ""

    def json(self) -> Any:
        return parse_json(self.text)


def parse_json(text: str) -> Any:
    """Lenient JSON extraction: small local models often wrap JSON in prose or code fences."""
    t = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if fence:
        t = fence.group(1).strip()
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass
    start = min([i for i in (t.find("{"), t.find("[")) if i >= 0], default=-1)
    if start >= 0:
        end = max(t.rfind("}"), t.rfind("]"))
        if end > start:
            try:
                return json.loads(t[start : end + 1])
            except json.JSONDecodeError:
                pass
    raise LLMError("Model output is not valid JSON")


class LLMClient:
    provider = "none"

    def __init__(self, model: str = "", base_url: str = "", api_key: str = "", timeout_s: float = 120, temperature: float = 0.1) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout_s = timeout_s
        self.temperature = temperature

    @property
    def available(self) -> bool:
        return True

    def complete(self, messages: list[Message], json_schema: dict[str, Any] | None = None, max_tokens: int = 1500) -> LLMResult:
        raise LLMError("No language model is configured")

    def stream(self, messages: list[Message], max_tokens: int = 1500) -> Iterator[str]:
        yield self.complete(messages, max_tokens=max_tokens).text

    def health(self) -> dict[str, Any]:
        return {"reachable": False, "detail": "no provider"}


class NoLLM(LLMClient):
    provider = "none"

    @property
    def available(self) -> bool:
        return False


class OllamaClient(LLMClient):
    provider = "ollama"

    def _body(self, messages: list[Message], stream: bool, json_schema: dict[str, Any] | None, max_tokens: int) -> dict[str, Any]:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "stream": stream,
                                "options": {"temperature": self.temperature, "num_predict": max_tokens, "num_ctx": 16384}}
        if json_schema is not None:
            body["format"] = json_schema  # Ollama structured outputs: constrains decoding to the schema
        return body

    def complete(self, messages: list[Message], json_schema: dict[str, Any] | None = None, max_tokens: int = 1500) -> LLMResult:
        t0 = time.perf_counter()
        try:
            r = httpx.post(f"{self.base_url}/api/chat", json=self._body(messages, False, json_schema, max_tokens), timeout=self.timeout_s)
        except httpx.HTTPError as e:
            raise LLMError(f"Ollama not reachable at {self.base_url} ({type(e).__name__})") from e
        if r.status_code != 200:
            raise LLMError(f"Ollama returned HTTP {r.status_code}: {r.text[:200]}")
        d = r.json()
        return LLMResult(text=d.get("message", {}).get("content", ""), prompt_tokens=int(d.get("prompt_eval_count") or 0),
                         completion_tokens=int(d.get("eval_count") or 0), latency_ms=(time.perf_counter() - t0) * 1000, model=self.model)

    def stream(self, messages: list[Message], max_tokens: int = 1500) -> Iterator[str]:
        try:
            with httpx.stream("POST", f"{self.base_url}/api/chat", json=self._body(messages, True, None, max_tokens), timeout=self.timeout_s) as r:
                if r.status_code != 200:
                    raise LLMError(f"Ollama returned HTTP {r.status_code}")
                for line in r.iter_lines():
                    if not line:
                        continue
                    d = json.loads(line)
                    chunk = d.get("message", {}).get("content", "")
                    if chunk:
                        yield chunk
                    if d.get("done"):
                        _last_usage.value = (int(d.get("prompt_eval_count") or 0), int(d.get("eval_count") or 0))
                        break
        except httpx.HTTPError as e:
            raise LLMError(f"Ollama not reachable at {self.base_url} ({type(e).__name__})") from e

    def health(self) -> dict[str, Any]:
        try:
            r = httpx.get(f"{self.base_url}/api/tags", timeout=3)
            names = [m.get("name") for m in r.json().get("models", [])]
        except Exception as e:  # noqa: BLE001
            return {"reachable": False, "detail": f"Ollama not reachable at {self.base_url} ({type(e).__name__})"}
        has = any(n == self.model or n.split(":")[0] == self.model or n == f"{self.model}:latest" for n in names)
        return {"reachable": True, "model_installed": has, "installed_models": names[:30],
                "detail": None if has else f"Model '{self.model}' is not pulled. Run: ollama pull {self.model}"}


class OpenAIClient(LLMClient):
    """OpenAI or any OpenAI-compatible endpoint (Gemini, vLLM, LM Studio, LiteLLM, …)."""

    provider = "openai"
    extra_body: dict[str, Any] = {}

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def _post(self, body: dict[str, Any]) -> httpx.Response:
        try:
            r = httpx.post(f"{self.base_url}/chat/completions", json=body, headers=self._headers(), timeout=self.timeout_s)
        except httpx.HTTPError as e:
            raise LLMError(f"{self.provider} endpoint not reachable ({type(e).__name__})") from e
        return r

    def complete(self, messages: list[Message], json_schema: dict[str, Any] | None = None, max_tokens: int = 1500) -> LLMResult:
        t0 = time.perf_counter()
        body: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": self.temperature,
                                "max_tokens": max_tokens, **self.extra_body}
        if json_schema is not None:
            body["response_format"] = {"type": "json_object"}
        r = self._post(body)
        if r.status_code == 400 and any(k in body for k in ("response_format", *self.extra_body)):
            # Some compatible servers reject optional fields: retry once with the plain request.
            body = {k: v for k, v in body.items() if k not in ("response_format", *self.extra_body)}
            r = self._post(body)
        if r.status_code != 200:
            raise LLMError(f"{self.provider} returned HTTP {r.status_code}: {_error_text(r)}")
        d = r.json()
        u = d.get("usage") or {}
        return LLMResult(text=d["choices"][0]["message"].get("content") or "", prompt_tokens=int(u.get("prompt_tokens") or 0),
                         completion_tokens=int(u.get("completion_tokens") or 0), latency_ms=(time.perf_counter() - t0) * 1000, model=self.model)

    def stream(self, messages: list[Message], max_tokens: int = 1500) -> Iterator[str]:
        body = {"model": self.model, "messages": messages, "temperature": self.temperature, "max_tokens": max_tokens,
                "stream": True, "stream_options": {"include_usage": True}, **self.extra_body}
        try:
            with httpx.stream("POST", f"{self.base_url}/chat/completions", json=body, headers=self._headers(), timeout=self.timeout_s) as r:
                if r.status_code != 200:
                    r.read()
                    raise LLMError(f"{self.provider} returned HTTP {r.status_code}: {_error_text(r)}")
                for line in r.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    d = json.loads(data)
                    if d.get("usage"):
                        u = d["usage"]
                        _last_usage.value = (int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0))
                    for ch in d.get("choices") or []:
                        piece = (ch.get("delta") or {}).get("content")
                        if piece:
                            yield piece
        except httpx.HTTPError as e:
            raise LLMError(f"{self.provider} endpoint not reachable ({type(e).__name__})") from e

    def health(self) -> dict[str, Any]:
        if not self.api_key and self.provider in ("gemini", "openai", "nvidia") and "127.0.0.1" not in self.base_url and "localhost" not in self.base_url:
            return {"reachable": False, "detail": "ADD_LLM_API_KEY is not set"}
        try:
            r = httpx.get(f"{self.base_url}/models", headers=self._headers(), timeout=8)
        except httpx.HTTPError as e:
            return {"reachable": False, "detail": f"{self.provider} endpoint not reachable ({type(e).__name__})"}
        if r.status_code in (401, 403):
            return {"reachable": False, "detail": f"API key rejected (HTTP {r.status_code}); check ADD_LLM_API_KEY"}
        if r.status_code != 200:
            return {"reachable": True, "detail": None}  # some servers have no /models; chat may still work
        ids = [str(m.get("id", "")).removeprefix("models/") for m in (r.json().get("data") or [])]
        has = self.model in ids
        families = ("gemini", "gpt", "nemotron", "llama", "qwen", "deepseek", "mistral", "kimi", "glm")
        chat_ids = [i for i in ids if any(f in i.lower() for f in families)][:40]
        return {"reachable": True, "model_installed": has, "installed_models": chat_ids,
                "detail": None if has else f"Model '{self.model}' is not available for this key. Set ADD_LLM_MODEL to one of the listed models."}


class GeminiClient(OpenAIClient):
    """Google Gemini through its OpenAI-compatible endpoint (API key from Google AI Studio)."""

    provider = "gemini"
    extra_body = {"reasoning_effort": "low"}  # keep planning fast; the agent's validation does the heavy lifting


THINK_RE = re.compile(r"<think>.*?(</think>|$)", re.S)


def strip_thinking(text: str) -> str:
    """Reasoning models may put their chain of thought in the answer as <think>…</think>; keep only the answer."""
    if "</think>" in text and "<think>" not in text:  # opening tag eaten by the template
        text = text.rsplit("</think>", 1)[1]
    return THINK_RE.sub("", text).strip()


class NvidiaClient(OpenAIClient):
    """NVIDIA API Catalog (build.nvidia.com, key starts with nvapi-) — OpenAI-compatible.

    Nemotron models reason before answering. The reasoning either comes back in a separate
    ``reasoning_content`` field (ignored here) or inline as <think>…</think> (stripped), and it
    counts against max_tokens — so the budget is raised to leave room for the actual answer.
    """

    provider = "nvidia"
    MIN_TOKENS = 4096

    def complete(self, messages: list[Message], json_schema: dict[str, Any] | None = None, max_tokens: int = 1500) -> LLMResult:
        res = super().complete(messages, json_schema, max(max_tokens, self.MIN_TOKENS))
        res.text = strip_thinking(res.text)
        return res

    def stream(self, messages: list[Message], max_tokens: int = 1500) -> Iterator[str]:
        buf, thinking, decided = "", False, False
        for piece in super().stream(messages, max(max_tokens, self.MIN_TOKENS)):
            if decided and not thinking:
                yield piece
                continue
            buf += piece
            if not decided:
                head = buf.lstrip()
                if len(head) < len("<think>") and "<think>".startswith(head):
                    continue  # not enough text yet to tell
                decided, thinking = True, head.startswith("<think>")
                if not thinking:
                    yield buf
                    buf = ""
                    continue
            if thinking and "</think>" in buf:
                thinking = False
                rest = buf.split("</think>", 1)[1].lstrip()
                buf = ""
                if rest:
                    yield rest
        if not decided and buf.strip():
            yield buf


def _error_text(r: httpx.Response) -> str:
    try:
        d = r.json()
        if isinstance(d, list) and d:
            d = d[0]
        msg = (d.get("error") or {}).get("message") if isinstance(d, dict) else None
        return str(msg or r.text)[:300]
    except Exception:  # noqa: BLE001
        return r.text[:300]


class AnthropicClient(LLMClient):
    provider = "anthropic"

    def complete(self, messages: list[Message], json_schema: dict[str, Any] | None = None, max_tokens: int = 1500) -> LLMResult:
        t0 = time.perf_counter()
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        if json_schema is not None:
            system += "\n\nRespond with a single JSON object only."
        msgs = [m for m in messages if m["role"] != "system"]
        body = {"model": self.model, "max_tokens": max_tokens, "temperature": self.temperature, "system": system, "messages": msgs}
        try:
            r = httpx.post(f"{self.base_url}/v1/messages", json=body, timeout=self.timeout_s,
                           headers={"x-api-key": self.api_key, "anthropic-version": "2023-06-01"})
        except httpx.HTTPError as e:
            raise LLMError(f"Anthropic API not reachable ({type(e).__name__})") from e
        if r.status_code != 200:
            raise LLMError(f"Anthropic API returned HTTP {r.status_code}: {r.text[:200]}")
        d = r.json()
        text = "".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")
        u = d.get("usage") or {}
        return LLMResult(text=text, prompt_tokens=int(u.get("input_tokens") or 0), completion_tokens=int(u.get("output_tokens") or 0),
                         latency_ms=(time.perf_counter() - t0) * 1000, model=self.model)

    def health(self) -> dict[str, Any]:
        return {"reachable": bool(self.api_key), "detail": None if self.api_key else "ADD_LLM_API_KEY is not set"}


class ScriptedLLM(LLMClient):
    """Test double: a function decides the reply from (purpose, messages)."""

    provider = "scripted"

    def __init__(self, responder: Callable[[str, list[Message]], str], model: str = "scripted") -> None:
        super().__init__(model=model)
        self.responder = responder
        self.calls: list[tuple[str, list[Message]]] = []

    def complete(self, messages: list[Message], json_schema: dict[str, Any] | None = None, max_tokens: int = 1500) -> LLMResult:
        purpose = messages[0]["content"].split("\n", 1)[0] if messages else ""
        self.calls.append((purpose, messages))
        text = self.responder(purpose, messages)
        if text is None:
            raise LLMError("scripted failure")
        return LLMResult(text=text, prompt_tokens=sum(len(m["content"]) // 4 for m in messages), completion_tokens=len(text) // 4, model=self.model)

    def health(self) -> dict[str, Any]:
        return {"reachable": True, "detail": None}


_last_usage = threading.local()
_override: LLMClient | None = None

DEFAULT_URLS = {"ollama": "http://127.0.0.1:11434", "openai": "https://api.openai.com/v1", "anthropic": "https://api.anthropic.com",
                "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
                "nvidia": "https://integrate.api.nvidia.com/v1"}
DEFAULT_MODELS = {"ollama": "qwen2.5:7b", "openai": "gpt-4o-mini", "anthropic": "claude-haiku-4-5", "gemini": "gemini-3.6-flash",
                  "nvidia": "nvidia/nemotron-3.5-lightning-30b-a3b"}


def docker_reachable(url: str) -> str:
    """Inside Docker, 127.0.0.1 is the container itself. compose sets ADD_LLM_DOCKER_HOST so a model server
    on the host machine (e.g. Ollama at 127.0.0.1:11434 in backend/.env) is still reachable."""
    url = url.rstrip("/")
    host = os.environ.get("ADD_LLM_DOCKER_HOST")
    if host:
        url = re.sub(r"//(127\.0\.0\.1|localhost)(?=[:/]|$)", f"//{host}", url)
    return url


def get_llm() -> LLMClient:
    if _override is not None:
        return _override
    st = get_settings()
    provider = st.llm_provider.lower()
    cls = {"ollama": OllamaClient, "openai": OpenAIClient, "anthropic": AnthropicClient, "gemini": GeminiClient,
           "nvidia": NvidiaClient}.get(provider)
    if cls is None:
        return NoLLM()
    return cls(model=st.llm_model or DEFAULT_MODELS[provider], base_url=docker_reachable(st.llm_base_url or DEFAULT_URLS[provider]), api_key=st.llm_api_key,
               timeout_s=st.llm_timeout_s, temperature=st.llm_temperature)


def set_llm_override(client: LLMClient | None) -> None:
    """Used by tests (and could be used by an admin endpoint) to swap the model at runtime."""
    global _override
    _override = client


@dataclass
class Meter:
    """Per-run accounting for budgets and traces."""

    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    tool_calls: int = 0
    llm_log: list[dict[str, Any]] = field(default_factory=list)

    @property
    def tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens
