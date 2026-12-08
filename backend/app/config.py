"""Runtime configuration. Production never invents an API key."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_ROOT.parent
ENV_FILE = PROJECT_ROOT / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE) if ENV_FILE.exists() else None,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    llm_api_key: str = ""
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_disable_thinking_mode: Literal["auto", "off", "strict"] = "auto"
    host: str = "127.0.0.1"
    backend_port: int = 8000
    frontend_port: int = 3000
    database_url: str = ""

    @property
    def resolved_database_url(self) -> str:
        env = os.environ.get("DATABASE_URL", "").strip()
        if env:
            return env
        if self.database_url.strip():
            return self.database_url.strip()
        path = BACKEND_ROOT / "data" / "efango.db"
        return f"sqlite:///{path}"

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key.strip())


def get_settings() -> Settings:
    return Settings()


def llm_call_params(slug: str) -> dict:
    """Per-agent overrides. A new dict is built on every call."""
    slug_key = slug.upper().replace("-", "_")
    defaults = {
        "efango": (0.3, 1200),
        "evidence": (0.1, 1800),
        "research": (0.1, 1600),
        "adversarial": (0.4, 1400),
        "review": (0.1, 1400),
    }
    temperature, max_tokens = defaults.get(slug, (0.2, 1200))
    env_temp = os.environ.get(f"LLM_TEMPERATURE_{slug_key}")
    env_tokens = os.environ.get(f"LLM_MAX_TOKENS_{slug_key}")
    env_model = os.environ.get(f"LLM_MODEL_{slug_key}")
    if env_temp:
        temperature = float(env_temp)
    if env_tokens:
        max_tokens = int(env_tokens)
    return {
        "temperature": temperature,
        "max_tokens": max_tokens,
        "model": env_model.strip() if env_model else None,
    }
