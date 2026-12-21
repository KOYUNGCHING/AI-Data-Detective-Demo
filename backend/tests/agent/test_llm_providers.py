"""OpenAI-compatible / Gemini adapter against a local fake server (no network, no real key)."""
from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.agents.llm import GeminiClient, LLMError, NvidiaClient, OpenAIClient, parse_json, strip_thinking

seen: list[dict] = []
fake = FastAPI()


@fake.get("/v1beta/openai/models")
def models(request: Request) -> JSONResponse:
    if request.headers.get("authorization") != "Bearer good-key":
        return JSONResponse([{"error": {"code": 401, "message": "API key not valid."}}], status_code=401)
    return JSONResponse({"object": "list", "data": [{"id": "models/gemini-3.6-flash"}, {"id": "models/gemini-3.5-flash-lite"}]})


@fake.post("/v1beta/openai/chat/completions")
async def chat(request: Request):  # type: ignore[no-untyped-def]
    body = await request.json()
    seen.append(body)
    if "reasoning_effort" in body and body.get("model") == "strict-model":
        return JSONResponse([{"error": {"code": 400, "message": "Unknown name reasoning_effort"}}], status_code=400)
    if body.get("model") == "thinker":  # a reasoning model that puts its thoughts inline
        if body.get("stream"):
            def think_gen() -> Iterator[str]:
                for piece in ["<thi", "nk>先想", "一下</th", "ink>\n", "答案", "是 42"]:
                    yield "data: " + json.dumps({"choices": [{"delta": {"content": piece}}]}, ensure_ascii=False) + "\n\n"
                yield "data: [DONE]\n\n"
            return StreamingResponse(think_gen(), media_type="text/event-stream")
        return {"choices": [{"message": {"role": "assistant", "content": '<think>plan…</think>\n{"intent": "eda", "steps": []}'}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 9}}
    if body.get("stream"):
        def gen() -> Iterator[str]:
            for piece in ["你好，", "這是", "串流回答。"]:
                yield "data: " + json.dumps({"choices": [{"delta": {"content": piece}}]}, ensure_ascii=False) + "\n\n"
            yield "data: " + json.dumps({"choices": [], "usage": {"prompt_tokens": 42, "completion_tokens": 7}}) + "\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")
    content = '```json\n{"intent": "chat", "steps": []}\n```' if body.get("response_format") else "plain"
    return {"choices": [{"message": {"role": "assistant", "content": content}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(fake, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/v1beta/openai"
    server.should_exit = True


def test_gemini_complete_json_and_streaming(base_url: str) -> None:
    c = GeminiClient(model="gemini-3.6-flash", base_url=base_url, api_key="good-key")
    r = c.complete([{"role": "user", "content": "hi"}], json_schema={"type": "object"})
    assert parse_json(r.text) == {"intent": "chat", "steps": []} and r.prompt_tokens == 10
    assert seen[-1]["reasoning_effort"] == "low" and seen[-1]["response_format"] == {"type": "json_object"}
    assert "".join(c.stream([{"role": "user", "content": "hi"}])) == "你好，這是串流回答。"
    from app.agents.llm import _last_usage

    assert _last_usage.value == (42, 7)


def test_optional_fields_retry_on_400(base_url: str) -> None:
    c = GeminiClient(model="strict-model", base_url=base_url, api_key="good-key")
    assert c.complete([{"role": "user", "content": "hi"}]).text == "plain"
    assert "reasoning_effort" not in seen[-1]


def test_health_lists_models_and_detects_bad_key(base_url: str) -> None:
    ok = GeminiClient(model="gemini-3.6-flash", base_url=base_url, api_key="good-key").health()
    assert ok["reachable"] and ok["model_installed"] and "gemini-3.5-flash-lite" in ok["installed_models"]
    wrong_model = GeminiClient(model="gemini-9-ultra", base_url=base_url, api_key="good-key").health()
    assert wrong_model["model_installed"] is False and "ADD_LLM_MODEL" in wrong_model["detail"]
    bad = GeminiClient(model="gemini-3.6-flash", base_url=base_url, api_key="bad").health()
    assert not bad["reachable"] and "rejected" in bad["detail"]
    assert "not set" in GeminiClient(model="x", base_url="https://example.invalid/v1", api_key="").health()["detail"]


def test_http_error_message_is_readable(base_url: str) -> None:
    c = OpenAIClient(model="m", base_url=base_url.replace("/openai", "/nope"), api_key="good-key")
    with pytest.raises(LLMError) as e:
        c.complete([{"role": "user", "content": "hi"}])
    assert "HTTP 404" in str(e.value)


def test_env_file_is_loaded(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.core import config

    env = tmp_path / ".env"
    env.write_text("ADD_LLM_PROVIDER=gemini\nADD_LLM_MODEL=gemini-3.5-flash-lite\nADD_MAX_UPLOAD_MB=0\n")
    monkeypatch.setenv("ADD_ENV_FILE", str(env))
    for k in ("ADD_LLM_PROVIDER", "ADD_LLM_MODEL", "ADD_MAX_UPLOAD_MB"):
        monkeypatch.delenv(k, raising=False)
    config.get_settings.cache_clear()
    try:
        st = config.get_settings()
        assert (st.llm_provider, st.llm_model, st.max_upload_mb) == ("gemini", "gemini-3.5-flash-lite", 0)
    finally:
        for k in ("ADD_LLM_PROVIDER", "ADD_LLM_MODEL", "ADD_MAX_UPLOAD_MB"):
            monkeypatch.delenv(k, raising=False)
        config.get_settings.cache_clear()


def test_nvidia_strips_inline_thinking(base_url: str) -> None:
    c = NvidiaClient(model="thinker", base_url=base_url, api_key="good-key")
    r = c.complete([{"role": "user", "content": "plan"}], json_schema={"type": "object"}, max_tokens=800)
    assert parse_json(r.text) == {"intent": "eda", "steps": []}
    assert seen[-1]["max_tokens"] >= NvidiaClient.MIN_TOKENS  # room for reasoning + answer
    assert "".join(c.stream([{"role": "user", "content": "hi"}])) == "答案是 42"


def test_nvidia_plain_stream_passes_through(base_url: str) -> None:
    c = NvidiaClient(model="gemini-3.6-flash", base_url=base_url, api_key="good-key")
    assert "".join(c.stream([{"role": "user", "content": "hi"}])) == "你好，這是串流回答。"


def test_strip_thinking_variants() -> None:
    assert strip_thinking("<think>a</think> b") == "b"
    assert strip_thinking("a</think>b") == "b"           # opening tag consumed by the chat template
    assert strip_thinking("<think>never closed") == ""
    assert strip_thinking("no thoughts") == "no thoughts"


def test_docker_reachable_rewrites_only_local_hosts(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.agents.llm import docker_reachable

    assert docker_reachable("http://127.0.0.1:11434/") == "http://127.0.0.1:11434"  # outside Docker: unchanged
    monkeypatch.setenv("ADD_LLM_DOCKER_HOST", "host.docker.internal")
    assert docker_reachable("http://127.0.0.1:11434") == "http://host.docker.internal:11434"
    assert docker_reachable("http://localhost/v1") == "http://host.docker.internal/v1"
    assert docker_reachable("https://integrate.api.nvidia.com/v1") == "https://integrate.api.nvidia.com/v1"
    assert docker_reachable("http://localhost.example.com/v1") == "http://localhost.example.com/v1"
