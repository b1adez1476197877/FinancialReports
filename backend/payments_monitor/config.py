import os
import re
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from pydantic import BaseModel, Field, HttpUrl
import yaml


class SourceConfig(BaseModel):
    key: str = Field(pattern=r"^[a-z0-9-]+$")
    name: str
    adapter: Literal[
        "bis", "fsb", "imf", "ecb", "fed", "boj", "psr", "fpc", "atlantic", "paypers", "pymnts",
        "world-bank", "swift", "boe", "rba", "fca", "occ", "senate-banking", "epc", "wef",
        "fasb", "mckinsey", "bernstein", "globalpayments", "worldpay",
    ] = "bis"
    directory: HttpUrl
    research_directory: HttpUrl | None = None
    progress_directory: HttpUrl | None = None
    joint_directory: HttpUrl | None = None
    allowed_hosts: list[str] = Field(min_length=1)
    interval_minutes: int = Field(ge=1)
    initial_days: int = Field(ge=1)
    overlap_days: int = Field(ge=1)
    max_directory_pages: int = Field(ge=1, le=30)
    retain_files: bool = False
    topic_patterns: list[str] = Field(min_length=1)

    def patterns(self) -> tuple[re.Pattern, ...]:
        return tuple(re.compile(pattern, re.IGNORECASE) for pattern in self.topic_patterns)


class Limits(BaseModel):
    request_timeout_seconds: int = Field(gt=0)
    max_html_bytes: int = Field(gt=0)
    max_pdf_bytes: int = Field(gt=0)
    max_pdf_pages: int = Field(gt=0)
    max_summary_pages: int = Field(gt=0)
    max_summary_chars: int = Field(gt=0)
    model_jobs_per_cycle: int = Field(gt=0)
    max_attempts: int = Field(gt=0)


class Settings(BaseModel):
    source: SourceConfig
    additional_sources: list[SourceConfig] = Field(default_factory=list)
    limits: Limits
    timezone: str
    data_dir: Path
    schedule: bool = True
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: str = Field(default="", repr=False)

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_base_url and self.llm_model and self.llm_api_key)

    @property
    def sources(self) -> tuple[SourceConfig, ...]:
        return (self.source, *self.additional_sources)


def load_settings() -> Settings:
    backend = Path(__file__).resolve().parents[1]
    load_dotenv(backend.parent / ".env")
    config_path = Path(os.getenv("PAYMENTS_CONFIG", str(backend / "config.yaml")))
    with config_path.open(encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    settings = Settings.model_validate({
        **config,
        "data_dir": Path(os.getenv("PAYMENTS_DATA_DIR", str(backend.parent / "data"))).resolve(),
        "schedule": os.getenv("PAYMENTS_SCHEDULE", "1") != "0",
        "llm_base_url": os.getenv("LLM_BASE_URL", "https://api.deepseek.com").strip().rstrip("/"),
        "llm_model": os.getenv("LLM_MODEL", "deepseek-flash").strip(),
        "llm_api_key": os.getenv("LLM_API_KEY", "").strip(),
    })
    keys = [source.key for source in settings.sources]
    if len(keys) != len(set(keys)):
        raise ValueError("Configured source keys must be unique")
    for source in settings.sources:
        source.patterns()
    ZoneInfo(settings.timezone)
    return settings
