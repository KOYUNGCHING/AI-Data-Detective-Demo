"""Application settings, read from environment variables (see .env.example)."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


class Settings(BaseModel):
    app_name: str = "AI Data Detective"
    api_prefix: str = "/api/v1"
    data_dir: Path
    database_url: str
    max_upload_mb: int
    sql_row_limit: int
    sql_timeout_s: float
    sql_memory_limit: str
    preview_page_size_max: int
    eda_sample_size: int
    eda_max_charts: int
    ml_max_workers: int
    cors_origins: list[str]
    sandbox_mode: str
    sandbox_url: str
    sandbox_timeout_s: float
    sandbox_memory_mb: int
    sandbox_concurrency: int
    llm_provider: str
    llm_model: str
    llm_base_url: str
    llm_api_key: str
    llm_timeout_s: float
    llm_temperature: float
    agent_max_tool_calls: int
    agent_max_llm_calls: int
    agent_max_retries: int
    agent_timeout_s: float
    agent_max_tokens: int
    agent_max_handoffs: int
    agent_max_subtasks: int
    agent_max_code_attempts: int
    embed_provider: str
    embed_model: str
    auth_mode: str = "none"  # none | local
    allow_signup: bool = False
    session_days: int = 7
    # Phase 3 job queue (spec §36): inline = thread pool in the API process; rq = Redis + RQ workers
    # public deployments: the first (owner) account can only be created with this code (docs/DEPLOY_ORACLE.md)
    setup_token: str = ""
    queue_backend: str = "inline"
    redis_url: str = "redis://localhost:6379/0"
    job_timeout_s: int = 3600
    max_jobs_per_workspace: int = 4
    job_stale_s: int = 300

    @property
    def originals_dir(self) -> Path:
        return self.data_dir / "originals"

    @property
    def versions_dir(self) -> Path:
        return self.data_dir / "versions"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def artifacts_dir(self) -> Path:
        return self.data_dir / "artifacts"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.originals_dir, self.versions_dir, self.artifacts_dir, self.tmp_dir):
            d.mkdir(parents=True, exist_ok=True)


BACKEND_DIR = Path(__file__).resolve().parents[2]


def _load_env_file() -> None:
    """Read backend/.env (or ADD_ENV_FILE) if present. Real environment variables always win."""
    path = Path(os.environ.get("ADD_ENV_FILE", BACKEND_DIR / ".env"))
    if not path.is_file():
        return
    try:
        from dotenv import load_dotenv
    except ImportError:  # pragma: no cover — python-dotenv is in requirements
        return
    load_dotenv(path, override=False)


@lru_cache
def get_settings() -> Settings:
    _load_env_file()
    data_dir = Path(_env("ADD_DATA_DIR", str(Path(__file__).resolve().parents[3] / "data" / "storage")))
    return Settings(
        data_dir=data_dir,
        database_url=_env("ADD_DATABASE_URL", f"sqlite:///{data_dir / 'metadata.db'}"),
        max_upload_mb=int(_env("ADD_MAX_UPLOAD_MB", "2048")),  # 0 = no limit
        sql_row_limit=int(_env("ADD_SQL_ROW_LIMIT", "5000")),
        sql_timeout_s=float(_env("ADD_SQL_TIMEOUT_S", "10")),
        sql_memory_limit=_env("ADD_SQL_MEMORY_LIMIT", "1GB"),
        preview_page_size_max=int(_env("ADD_PREVIEW_PAGE_SIZE_MAX", "500")),
        eda_sample_size=int(_env("ADD_EDA_SAMPLE_SIZE", "50000")),
        eda_max_charts=int(_env("ADD_EDA_MAX_CHARTS", "16")),
        ml_max_workers=int(_env("ADD_ML_MAX_WORKERS", "2")),
        sandbox_mode=_env("ADD_SANDBOX_MODE", "local"),  # local | remote | disabled
        sandbox_url=_env("ADD_SANDBOX_URL", "http://sandbox-runner:8100"),
        sandbox_timeout_s=float(_env("ADD_SANDBOX_TIMEOUT_S", "30")),
        sandbox_memory_mb=int(_env("ADD_SANDBOX_MEMORY_MB", "2048")),
        sandbox_concurrency=int(_env("ADD_SANDBOX_CONCURRENCY", "2")),
        llm_provider=_env("ADD_LLM_PROVIDER", "ollama"),  # ollama | gemini | openai | anthropic | none
        llm_model=_env("ADD_LLM_MODEL", ""),  # empty = provider default (see agents/llm.py DEFAULT_MODELS)
        llm_base_url=_env("ADD_LLM_BASE_URL", ""),  # default per provider
        llm_api_key=_env("ADD_LLM_API_KEY", ""),
        llm_timeout_s=float(_env("ADD_LLM_TIMEOUT_S", "120")),
        llm_temperature=float(_env("ADD_LLM_TEMPERATURE", "0.1")),
        agent_max_tool_calls=int(_env("ADD_AGENT_MAX_TOOL_CALLS", "12")),
        agent_max_llm_calls=int(_env("ADD_AGENT_MAX_LLM_CALLS", "16")),
        agent_max_retries=int(_env("ADD_AGENT_MAX_RETRIES", "2")),
        agent_timeout_s=float(_env("ADD_AGENT_TIMEOUT_S", "600")),
        agent_max_tokens=int(_env("ADD_AGENT_MAX_TOKENS", "120000")),
        agent_max_handoffs=int(_env("ADD_AGENT_MAX_HANDOFFS", "2")),
        agent_max_subtasks=int(_env("ADD_AGENT_MAX_SUBTASKS", "3")),
        agent_max_code_attempts=int(_env("ADD_AGENT_MAX_CODE_ATTEMPTS", "3")),
        embed_provider=_env("ADD_EMBED_PROVIDER", "none").lower(),
        embed_model=_env("ADD_EMBED_MODEL", ""),
        auth_mode=_env("ADD_AUTH_MODE", "none").lower(),
        allow_signup=_env("ADD_ALLOW_SIGNUP", "0").lower() in ("1", "true", "yes"),
        session_days=int(_env("ADD_SESSION_DAYS", "7")),
        setup_token=_env("ADD_SETUP_TOKEN", ""),
        queue_backend=_env("ADD_QUEUE_BACKEND", "inline").lower(),
        redis_url=_env("ADD_REDIS_URL", "redis://localhost:6379/0"),
        job_timeout_s=int(_env("ADD_JOB_TIMEOUT_S", "3600")),
        max_jobs_per_workspace=int(_env("ADD_MAX_JOBS_PER_WORKSPACE", "4")),
        job_stale_s=int(_env("ADD_JOB_STALE_S", "300")),
        cors_origins=[o.strip() for o in _env("ADD_CORS_ORIGINS", "http://localhost:5173").split(",") if o.strip()],
    )
