"""Application settings, read from environment variables / `.env`."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="EXAMARU_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # postgresql+psycopg://user:password@host:5432/dbname
    database_url: str = "postgresql+psycopg://examaru:examaru@localhost:5432/examaru"
    # Used to sign the session cookie. MUST be set in production.
    secret_key: str = "change-me"
    # Directory for downloaded question images and other runtime data.
    data_dir: Path = Path("data")
    # Set to true when served via HTTPS (reverse proxy) so cookies get the Secure flag.
    cookie_secure: bool = False
    session_max_age_days: int = 30
    # Time zone for displaying timestamps (stored in UTC).
    timezone: str = "Europe/Berlin"
    # Max. upload size for question files in MB.
    max_upload_mb: int = 50

    # Leitner: interval per box, counted in *rounds* (box 1 .. box 5).
    # Comma-separated, e.g. "1,2,4,8,16".
    leitner_intervals: str = "1,2,4,8,16"
    default_round_size: int = 20
    # Max. share of brand-new questions in a Leitner round.
    new_card_ratio: float = 0.3
    # A wrongly answered question is shown again this many questions later.
    repeat_wrong_after: int = 3
    # How often a question may reappear within one round after wrong answers.
    max_repeats_per_round: int = 2
    # Questions below this consensus (0..1) count as disputed.
    disputed_threshold: float = 0.6

    # Image fetcher
    image_fetch_delay_seconds: float = 3.0
    # HTML cache of the examtopics-scraper (.examtopics_cache): pages are read from there
    scraper_cache_dir: Path | None = None
    image_fetch_timeout_seconds: float = 30.0
    # Scraper: reuse cached discussion listing pages this long (hours, default 4 weeks).
    # New questions published on ExamTopics after that are only found with a fresh listing.
    scraper_list_cache_hours: float = 672
    image_fetch_user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36"
    )

    @field_validator("leitner_intervals")
    @classmethod
    def _check_intervals(cls, v: str) -> str:
        try:
            values = [int(x) for x in v.replace(";", ",").split(",") if x.strip()]
        except ValueError as exc:
            raise ValueError("EXAMARU_LEITNER_INTERVALS must be integers") from exc
        if len(values) != 5 or any(i < 1 for i in values):
            raise ValueError("EXAMARU_LEITNER_INTERVALS needs exactly 5 positive integers")
        return ",".join(str(i) for i in values)

    @property
    def intervals(self) -> list[int]:
        """Interval in rounds for box 1..5 (index 0 = box 1)."""
        return [int(x) for x in self.leitner_intervals.split(",")]

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"


@lru_cache
def get_settings() -> Settings:
    return Settings()
