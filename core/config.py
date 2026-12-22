"""Application settings, loaded from environment variables and an optional .env file.

See architecture.md section 11 for what each setting does.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal, Optional

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# M1/ (project root), so paths work no matter where the app is started from.
PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",  # E0-04: a missing .env is fine; defaults apply
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Credentials. Optional: without a key the app runs in rule-based fallback mode (E0-01).
    groq_api_key: Optional[SecretStr] = None

    # LLM (Groq)
    llm_model: str = "openai/gpt-oss-120b"
    # json_schema: strict structured output (only some Groq models support it).
    # json_object: JSON mode, for models without structured outputs.
    llm_json_mode: Literal["json_schema", "json_object"] = "json_schema"
    # Only for reasoning models such as openai/gpt-oss-*; leave empty for others (e.g. Llama).
    # "low" keeps answers fast and well within the free tier's tokens-per-minute limit.
    llm_reasoning_effort: Optional[Literal["none", "low", "medium", "high"]] = "low"
    llm_temperature: float = Field(0.2, ge=0, le=2)
    llm_max_tokens: int = Field(2048, ge=256, le=32768)
    # Groq usually answers in 1-3 s. The SDK retries twice, so worst case is about 3x this.
    llm_timeout_s: float = Field(20.0, gt=0)

    # Recommendation behaviour
    shortlist_size: int = Field(15, ge=1, le=100)
    default_top_k: int = Field(5, ge=1, le=10)

    # Response cache (Phase 7): repeated identical searches reuse the LLM's answer instead of
    # spending Groq's small free-tier quota. Only LLM-ranked responses are cached. 0 = off.
    response_cache_size: int = Field(256, ge=0, le=100_000)
    response_cache_ttl_s: float = Field(3600.0, ge=0)

    # Semantic search (Phase 7): when free text is given, the shortlist favours restaurants
    # whose profile (type, cuisines, dishes, tags, reviews) means something similar.
    # Needs data/embeddings.npz from `python -m ingestion.build_embeddings`; without it,
    # ranking falls back to rating and votes. The model runs locally (fastembed, ONNX).
    semantic_search: bool = True
    # Share of the shortlist score from similarity; the rest is popularity (rating x votes).
    semantic_weight: float = Field(0.5, ge=0, le=1)
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embeddings_path: Path = Path("data/embeddings.npz")
    # Where the model is downloaded (once, about 70 MB). fastembed's default is a temp folder.
    embedding_cache_dir: Path = Path("data/models")

    # Budget tiers: cost for two, INR (architecture.md section 6.2)
    budget_low_max: int = Field(300, gt=0)
    budget_medium_max: int = Field(700, gt=0)

    # API
    # Comma-separated origins allowed to call the API from a browser (E4-11). Empty = no CORS.
    # Streamlit calls the API from its server, so it does not need CORS.
    cors_origins: str = ""

    # UI (Streamlit)
    api_url: str = "http://127.0.0.1:8000"
    # Longer than the API's worst case (Groq timeout x retries), so the UI doesn't give up first (E5-06).
    ui_timeout_s: float = Field(90.0, gt=0)

    # Data
    data_path: Path = Path("data/restaurants.parquet")

    @field_validator("groq_api_key", mode="before")
    @classmethod
    def _blank_key_is_none(cls, value):
        # E0-03: GROQ_API_KEY="" counts as not set.
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        return value

    @field_validator("llm_reasoning_effort", mode="before")
    @classmethod
    def _blank_effort_is_none(cls, value):
        if isinstance(value, str) and not value.strip():
            return None
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("llm_model")
    @classmethod
    def _model_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("LLM_MODEL must not be empty")
        return value.strip()

    @model_validator(mode="after")
    def _check_budget_order(self) -> "Settings":
        # E0-06: tiers would overlap otherwise.
        if self.budget_low_max >= self.budget_medium_max:
            raise ValueError(
                f"BUDGET_LOW_MAX ({self.budget_low_max}) must be less than "
                f"BUDGET_MEDIUM_MAX ({self.budget_medium_max})"
            )
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def resolved_data_path(self) -> Path:
        """DATA_PATH as an absolute path; relative paths are taken from the project root."""
        return self._resolve(self.data_path)

    @property
    def resolved_embeddings_path(self) -> Path:
        return self._resolve(self.embeddings_path)

    @property
    def resolved_embedding_cache_dir(self) -> Path:
        return self._resolve(self.embedding_cache_dir)

    @staticmethod
    def _resolve(path: Path) -> Path:
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def api_key_value(self) -> Optional[str]:
        return self.groq_api_key.get_secret_value() if self.groq_api_key else None


@lru_cache
def get_settings() -> Settings:
    """Shared settings instance. Invalid values fail fast here (E0-05)."""
    return Settings()
