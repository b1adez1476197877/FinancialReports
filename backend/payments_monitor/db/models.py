from datetime import date, datetime, timezone

from sqlalchemy import Date, DateTime, ForeignKey, JSON, String, Text, UniqueConstraint, cast, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Source(Base):
    __tablename__ = "sources"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str]
    directory: Mapped[str]
    last_success: Mapped[datetime | None] = mapped_column(DateTime)
    last_error: Mapped[str | None] = mapped_column(Text)


class Candidate(Base):
    __tablename__ = "candidates"
    __table_args__ = (UniqueConstraint("source_key", "url"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source_key: Mapped[str] = mapped_column(ForeignKey("sources.key"), index=True)
    url: Mapped[str]
    published_on: Mapped[date | None] = mapped_column(Date)
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    historical: Mapped[bool]
    status: Mapped[str] = mapped_column(String, default="pending")
    reason: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(default=0)
    next_check: Mapped[datetime | None] = mapped_column(DateTime)


class Series(Base):
    __tablename__ = "report_series"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_key: Mapped[str] = mapped_column(ForeignKey("sources.key"))
    title: Mapped[str]


class Report(Base):
    __tablename__ = "report_versions"
    __table_args__ = (UniqueConstraint("source_key", "stable_id", "revision"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("report_series.id"), index=True)
    source_key: Mapped[str] = mapped_column(ForeignKey("sources.key"), index=True)
    stable_id: Mapped[str]
    revision: Mapped[int] = mapped_column(default=1)
    title: Mapped[str]
    publisher: Mapped[str]
    url: Mapped[str] = mapped_column(index=True)
    related_urls: Mapped[list[str]] = mapped_column(JSON, default=list)
    published_on: Mapped[date | None] = mapped_column(Date, index=True)
    published_period: Mapped[str | None] = mapped_column(String)
    discovered_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    report_type: Mapped[str] = mapped_column(String, index=True)
    version_label: Mapped[str]
    official_abstract: Mapped[str | None] = mapped_column(Text)
    content_hash: Mapped[str | None] = mapped_column(String, index=True)
    text_hash: Mapped[str | None] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, index=True)
    summary_basis: Mapped[str | None] = mapped_column(String)
    excerpts: Mapped[list[dict]] = mapped_column(JSON, default=list)
    summary_attempts: Mapped[int] = mapped_column(default=0)
    next_summary: Mapped[datetime | None] = mapped_column(DateTime)
    error: Mapped[str | None] = mapped_column(Text)
    historical: Mapped[bool]


class Asset(Base):
    __tablename__ = "report_assets"
    __table_args__ = (UniqueConstraint("report_id", "url"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("report_versions.id"), index=True)
    url: Mapped[str]
    name: Mapped[str]
    role: Mapped[str]
    media_type: Mapped[str]
    file_hash: Mapped[str | None] = mapped_column(String)
    local_path: Mapped[str | None] = mapped_column(String)
    extraction_status: Mapped[str]


def publication_order():
    return func.coalesce(cast(Report.published_on, String), Report.published_period).desc().nulls_last()


class Summary(Base):
    __tablename__ = "report_summaries"

    report_id: Mapped[int] = mapped_column(ForeignKey("report_versions.id"), primary_key=True)
    title_zh: Mapped[str]
    text_zh: Mapped[str] = mapped_column(Text)
    findings: Mapped[list[dict]] = mapped_column(JSON)
    basis: Mapped[str]
    generated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Notification(Base):
    __tablename__ = "notifications"

    report_id: Mapped[int] = mapped_column(ForeignKey("report_versions.id"), primary_key=True)
    target: Mapped[str] = mapped_column(String, primary_key=True)
    status: Mapped[str]
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Delivery(Base):
    __tablename__ = "notification_deliveries"

    report_id: Mapped[int] = mapped_column(ForeignKey("report_versions.id"), primary_key=True)
    channel: Mapped[str] = mapped_column(String, primary_key=True)
    status: Mapped[str] = mapped_column(String, default="pending")
    attempts: Mapped[int] = mapped_column(default=0)
    retry_at: Mapped[datetime | None] = mapped_column(DateTime)
