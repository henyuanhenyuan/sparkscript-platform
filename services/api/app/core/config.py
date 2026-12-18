from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_STUDIO_API_URL = "https://api.openai.com/v1"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+asyncpg://mcn:mcn@localhost:5432/mcn"
    session_secret: str = ""
    self_hosted: bool = True
    trust_proxy: bool = False
    dev_origins: str = ""
    admin_email: str = ""
    admin_password: str = ""
    admin_name: str = "负责人"
    rewrite_worker_token: str = ""
    local_audit_enabled: bool = True
    mcp_token: str = ""
    mcp_actor_email: str = ""
    mcp_allow_private: bool = False
    rpa_token: str = ""
    rpa_grace_seconds: int = 20
    rpa_agent_online_seconds: int = 120
    rpa_job_timeout_seconds: int = 600
    rpa_stale_seconds: int = 180
    rpa_concurrency: int = 2
    rpa_local_autostart: bool = True
    rpa_agent_site: str = ""
    rpa_douyin_state: str = ""
    rpa_buyin_state: str = ""
    rpa_buyin_url: str = ""
    buyin_auth_dir: str = ""
    buyin_browser_mode: Literal["persistent", "existing", "remote"] = "persistent"
    research_source_url: str = ""
    research_trusted_bridge_url: str = ""
    research_bridge_token: str = ""
    tikhub_base_url: str = "https://api.tikhub.io"
    tikhub_api_key: str = Field(default="", repr=False, exclude=True)
    speech_model_dir: str = "var/local-runtime/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
    speech_store_dir: str = "var/research-speech"
    rpa_headless: bool = True
    rpa_ollama_url: str = ""
    ollama_base_url: str = "http://host.docker.internal:11434"
    local_model: str = "qwen3:4b"
    embed_model: str = "bge-m3:latest"
    seed_path: str = "data/seed.json"
    hook_seed_path: str = "data/hook-seed.json"
    knowledge_corpus_path: str = "data/knowledge"
    rag_top_k: int = Field(default=40, ge=1, le=100)
    rag_top_n: int = Field(default=10, ge=1, le=20)
    vllm_base_url: str = ""
    # Older deployments can still specify production; model selection treats it as local.
    studio_model_mode: Literal["test", "production", "api"] = "test"
    studio_api_base_url: str = DEFAULT_STUDIO_API_URL
    studio_api_model: str = ""

    @model_validator(mode="after")
    def validate_rag_limits(self):
        if self.rag_top_n > self.rag_top_k:
            raise ValueError("RAG_TOP_N must not exceed RAG_TOP_K")
        return self


settings = Settings()
