from dataclasses import dataclass
from datetime import date, timedelta
from hashlib import sha256
import logging
from pathlib import Path
from urllib.parse import urlsplit

from filelock import FileLock, Timeout
import httpx
from pypdf.errors import PyPdfError
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from .config import Settings
from .content import Excerpt, digest, model_context, pdf_text, web_text
from .database import Asset, Candidate, Database, Notification, Report, Series, Source, Summary, publication_order, utcnow
from .source import Listing, PartialDiscoveryError, Publication, PublicationSource, SourceError, series_title
from .summarizer import SummaryClient, SummaryError


log = logging.getLogger(__name__)
SOURCE_FAILURES = (SourceError, httpx.HTTPError, PyPdfError)


@dataclass(frozen=True)
class Extraction:
    basis: str | None
    excerpts: tuple[Excerpt, ...]
    fingerprint: str | None
    text_hash: str | None
    file_hash: str | None = None
    local_path: str | None = None
    asset_status: str = "registered"


class Monitor:
    def __init__(self, settings: Settings, db: Database, source: PublicationSource, summarizer: SummaryClient) -> None:
        self.settings = settings
        self.db = db
        self.source = source
        self.summarizer = summarizer
        self.config = source.config
        self.key = self.config.key
        self.patterns = self.config.patterns()

    def initialize_source(self) -> None:
        with self.db.sessions.begin() as session:
            source = session.get(Source, self.key)
            if source is None:
                source = Source(key=self.key, name=self.config.name, directory=str(self.config.directory))
                session.add(source)
            source.name = self.config.name
            source.directory = str(self.config.directory)

    def run(self, urls: list[str] | None = None, *, summaries_only: bool = False, retry_reviewed: bool = False) -> dict:
        stats = {"discovered": 0, "processed": 0, "summarized": 0, "errors": 0, "busy": False}
        try:
            with FileLock(str(self.settings.data_dir / "monitor.lock"), timeout=0):
                self.initialize_source()
                if retry_reviewed:
                    with self.db.sessions.begin() as session:
                        session.execute(update(Report).where(
                            Report.source_key == self.key, Report.status == "review", Report.summary_basis.is_not(None)
                        ).values(status="pending_summary", next_summary=None, summary_attempts=0))
                self.run_locked(stats, urls, summaries_only)
        except Timeout:
            stats["busy"] = True
            log.info("Skipping cycle because another collector holds the lock")
        log.info("Monitor cycle %s", stats)
        return stats

    def run_locked(self, stats: dict, urls: list[str] | None, summaries_only: bool) -> None:
        cutoff = None
        targeted_ids = None
        if not summaries_only:
            if urls:
                items = [Listing(self.source.publication_url(url), None) for url in urls]
                targeted_ids = self.register(items, historical=True, complete_scan=False, force=True)
                stats["discovered"] = len(targeted_ids)
            else:
                cutoff = self.discover(stats)
            for candidate in self.pending_candidates(cutoff, targeted_ids):
                try:
                    self.process_candidate(candidate)
                except SOURCE_FAILURES as exc:
                    self.record_candidate_failure(candidate.id, str(exc))
                    stats["errors"] += 1
                else:
                    stats["processed"] += 1
        if self.settings.llm_configured:
            stats["summarized"], errors = self.summarize_pending()
            stats["errors"] += errors

    def discover(self, stats: dict) -> date | None:
        with self.db.sessions() as session:
            last_success = session.get(Source, self.key).last_success
        now = utcnow()
        if last_success:
            cutoff = (last_success - timedelta(days=self.config.overlap_days)).date()
        else:
            cutoff = (now - timedelta(days=self.config.initial_days)).date()
        try:
            items = self.source.discover(cutoff)
        except SOURCE_FAILURES as exc:
            partial = isinstance(exc, PartialDiscoveryError)
            if partial:
                stats["discovered"] = len(self.register(exc.items, historical=last_success is None, complete_scan=False))
            log.warning("Directory discovery failed for %s: %s", self.key, exc)
            with self.db.sessions.begin() as session:
                session.get(Source, self.key).last_error = str(exc)[:500]
            stats["errors"] += 1
            return cutoff if partial else None
        stats["discovered"] = len(self.register(items, historical=last_success is None, complete_scan=True))
        return cutoff

    def register(self, items: list[Listing], *, historical: bool, complete_scan: bool, force: bool = False) -> list[int]:
        ids = []
        with self.db.sessions.begin() as session:
            for item in items:
                candidate = session.scalar(select(Candidate).where(
                    Candidate.source_key == self.key, Candidate.url == item.url
                ))
                if candidate is None:
                    candidate = Candidate(
                        source_key=self.key, url=item.url, published_on=item.published_on, historical=historical
                    )
                    session.add(candidate)
                    session.flush()
                    ids.append(candidate.id)
                elif force:
                    candidate.next_check = None
                    ids.append(candidate.id)
                elif candidate.status == "indexed" and (
                    item.published_on is None or item.published_on != candidate.published_on
                ):
                    # An annual series can publish a new edition at its existing URL.
                    # Keep the usual recheck delay even for an undated directory entry.
                    candidate.status = "pending"
                    if item.published_on is not None:
                        candidate.published_on = item.published_on
            if complete_scan:
                source = session.get(Source, self.key)
                source.last_success = utcnow()
                source.last_error = None
        return ids

    def pending_candidates(self, cutoff: date | None, targeted_ids: list[int] | None) -> list[Candidate]:
        statement = select(Candidate).where(Candidate.source_key == self.key)
        if targeted_ids is not None:
            statement = statement.where(Candidate.id.in_(targeted_ids))
        else:
            due = or_(Candidate.next_check.is_(None), Candidate.next_check <= utcnow())
            pending = Candidate.status.in_(("pending", "retry"))
            if cutoff is not None:
                pending = or_(pending, Candidate.published_on >= cutoff)
            statement = statement.where(due, pending)
        with self.db.sessions() as session:
            return list(session.scalars(statement.order_by(Candidate.published_on.desc().nulls_last(), Candidate.id)))

    def record_candidate_failure(self, candidate_id: int, reason: str) -> None:
        with self.db.sessions.begin() as session:
            candidate = session.get(Candidate, candidate_id)
            candidate.attempts += 1
            candidate.status = "retry" if candidate.attempts < self.settings.limits.max_attempts else "review"
            candidate.next_check = utcnow() + timedelta(minutes=15 * candidate.attempts)
            candidate.reason = reason[:500]
        log.warning("Candidate %s could not be processed: %s", candidate_id, reason)

    def process_candidate(self, candidate: Candidate) -> None:
        pub = self.source.publication(candidate.url, candidate.published_on)
        if pub is None or not self.source.relates_to_payments(pub.title, f"{pub.abstract} {pub.topic_evidence}", self.patterns):
            with self.db.sessions.begin() as session:
                saved = session.get(Candidate, candidate.id)
                saved.status = "skipped" if pub is None or pub.abstract else "review"
                saved.reason = (
                    "The source does not classify this entry as a report."
                    if pub is None else "Publication metadata does not establish a relevant payments topic."
                )
                saved.next_check = utcnow() + timedelta(days=1)
                if saved.status == "skipped":
                    stable_id = (pub.stable_id if pub else None) or urlsplit(pub.url if pub else candidate.url).path
                    session.execute(update(Report).where(
                        Report.source_key == self.key, Report.stable_id == stable_id
                    ).values(status="excluded"))
            return
        extraction = self.extract(pub, allow_fallback=candidate.attempts + 1 >= self.settings.limits.max_attempts)
        with self.db.sessions.begin() as session:
            report = self.save_version(session, pub, candidate.historical, extraction)
            saved = session.get(Candidate, candidate.id)
            unverifiable_pdf_change = (
                extraction.basis == report.summary_basis == "pdf"
                and report.content_hash != extraction.fingerprint
                and report.text_hash == extraction.text_hash
            )
            saved.status = "review" if unverifiable_pdf_change else "indexed"
            saved.published_on = pub.published_on or saved.published_on
            saved.reason = "PDF bytes changed without an extracted text change." if unverifiable_pdf_change else None
            saved.attempts = 0
            saved.next_check = utcnow() + timedelta(days=1)
            log.info("Indexed report version %s: %s (%s)", report.id, pub.title, extraction.basis or "metadata")

    def extract(self, pub: Publication, *, allow_fallback: bool) -> Extraction:
        if pub.html_body:
            text_hash = digest(pub.html_body)
            return Extraction("html", web_text(pub.html_body, "报告正文"), text_hash, text_hash)
        main = next((document for document in pub.documents if document.role == "main"), None)
        file_hash = local_path = None
        asset_status = "registered"
        if main:
            try:
                data = pub.main_pdf_bytes
                if data is None:
                    _, data = self.source.fetch(main.url, self.settings.limits.max_pdf_bytes, pdf=True)
                file_hash = sha256(data).hexdigest()
                excerpts = pdf_text(data, self.settings.limits.max_pdf_pages)
                if self.config.retain_files:
                    local_path = self.store_file(file_hash, data)
                asset_status = "extracted" if excerpts else "not_text"
                if excerpts:
                    return Extraction(
                        "pdf", excerpts, file_hash, digest(" ".join(item.text for item in excerpts)),
                        file_hash, local_path, asset_status
                    )
            except SOURCE_FAILURES as exc:
                restricted = isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in {401, 403, 404, 410}
                if not allow_fallback and not restricted:
                    raise
                log.warning("Primary PDF unavailable; using publication abstract when present: %s", pub.url)
                asset_status = "unavailable"
        if pub.abstract:
            return Extraction(
                "abstract", web_text(pub.abstract, "官方摘要"), file_hash or digest(pub.abstract), digest(pub.abstract),
                file_hash, local_path, asset_status
            )
        return Extraction(None, (), file_hash, None, file_hash, local_path, asset_status)

    def store_file(self, fingerprint: str, data: bytes) -> str:
        relative = Path("documents") / f"{fingerprint}.pdf"
        path = self.settings.data_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            temp = path.with_suffix(".part")
            temp.write_bytes(data)
            temp.replace(path)
        return relative.as_posix()

    def get_series(self, session: Session, pub: Publication, latest: Report | None) -> int:
        existing = list(session.scalars(select(Report).where(Report.source_key == self.key)))
        related_ids = {
            other.series_id for other in existing
            if other.url in pub.related_urls or pub.url in other.related_urls
        }
        if latest:
            related_ids.add(latest.series_id)
        if not related_ids:
            series = Series(source_key=self.key, title=series_title(pub.title))
            session.add(series)
            session.flush()
            return series.id
        series_id = min(related_ids)
        for old_id in related_ids - {series_id}:
            session.execute(update(Report).where(Report.series_id == old_id).values(series_id=series_id))
            session.delete(session.get(Series, old_id))
        return series_id

    @staticmethod
    def move_publication_url(session: Session, report: Report, new_url: str) -> None:
        old_url = report.url
        landing = session.scalar(select(Asset).where(
            Asset.report_id == report.id, Asset.url == old_url, Asset.role.in_(("abstract", "web")),
        ))
        archive = session.scalar(select(Asset).where(Asset.report_id == report.id, Asset.url == new_url))
        if landing:
            if archive:
                session.delete(landing)
            else:
                landing.url = new_url
        summary = session.get(Summary, report.id)
        if summary:
            findings = [dict(finding) for finding in summary.findings]
            for finding in findings:
                if finding.get("source_url") == old_url:
                    finding["source_url"] = new_url
                    if archive and landing and finding.get("asset_id") == landing.id:
                        finding["asset_id"] = archive.id
            summary.findings = findings
        report.url = new_url

    def save_version(self, session: Session, pub: Publication, historical: bool, extraction: Extraction) -> Report:
        stable_id = pub.stable_id or urlsplit(pub.url).path
        latest = session.scalar(select(Report).where(
            Report.source_key == self.key, Report.stable_id == stable_id,
        ).order_by(Report.revision.desc()).limit(1))
        series_id = self.get_series(session, pub, latest)
        if latest and latest.summary_basis in {"html", "pdf"} and extraction.basis not in {"html", "pdf"}:
            return latest
        if (
            latest and latest.summary_basis == extraction.basis == "pdf"
            and latest.content_hash != extraction.fingerprint and latest.text_hash == extraction.text_hash
        ):
            # The changed layout or images cannot be confirmed from the extracted text.
            return latest
        same_content = latest and (
            latest.content_hash == extraction.fingerprint
            or (latest.text_hash is not None and latest.text_hash == extraction.text_hash)
            or latest.summary_basis is None
            or (latest.summary_basis == "abstract" and extraction.basis in {"html", "pdf"})
        )
        if latest and not same_content:
            prior = session.scalar(select(Report).where(
                Report.source_key == self.key, Report.stable_id == stable_id,
                Report.content_hash == extraction.fingerprint
            ).limit(1)) if extraction.fingerprint else None
            if prior:
                return prior
        report = latest if same_content else Report(
            series_id=series_id, source_key=self.key, stable_id=stable_id, url=pub.url,
            revision=latest.revision + 1 if latest else 1, historical=historical,
            status="pending_summary" if extraction.basis else "metadata",
        )
        if same_content and report.url != pub.url:
            # An annual report may move from the current edition URL to an archive.
            self.move_publication_url(session, report, pub.url)
        report.series_id = series_id
        report.title = pub.title
        report.publisher = pub.publisher
        report.published_on = pub.published_on
        report.published_period = pub.published_period
        report.report_type = pub.report_type
        report.version_label = pub.version_label or ("revision" if report.revision > 1 else "")
        report.official_abstract = pub.abstract or None
        report.related_urls = sorted(set(report.related_urls or []) | set(pub.related_urls))
        report.content_hash = extraction.fingerprint
        report.text_hash = extraction.text_hash
        if report.status == "excluded":
            if session.get(Summary, report.id):
                report.status = "complete"
            else:
                report.status = "pending_summary" if extraction.basis else "metadata"
            report.next_summary = None
        if report.status != "complete" or (report.summary_basis == "abstract" and extraction.basis in {"html", "pdf"}):
            improved = report.summary_basis != extraction.basis and extraction.basis is not None
            if report.id is None or improved or report.status == "metadata":
                report.status = "pending_summary" if extraction.basis else "metadata"
                report.next_summary = None
                report.summary_attempts = 0
                report.error = None
            report.summary_basis = extraction.basis
            report.excerpts = model_context(extraction.excerpts, self.settings.limits)
        session.add(report)
        session.flush()
        for document in pub.documents:
            asset = session.scalar(select(Asset).where(Asset.report_id == report.id, Asset.url == document.url))
            if asset is None:
                asset = Asset(report_id=report.id, url=document.url)
                session.add(asset)
            asset.name = document.name or Path(urlsplit(document.url).path).name
            asset.role = document.role
            asset.media_type = "application/pdf" if urlsplit(document.url).path.lower().endswith(".pdf") else "other"
            asset.extraction_status = "registered"
            if document.role == "main":
                asset.file_hash = extraction.file_hash
                asset.local_path = extraction.local_path
                asset.extraction_status = extraction.asset_status
        return report

    def summarize_pending(self) -> tuple[int, int]:
        with self.db.sessions() as session:
            reports = list(session.scalars(
                select(Report).where(
                    Report.source_key == self.key,
                    Report.status.in_(("pending_summary", "summary_retry")),
                    or_(Report.next_summary.is_(None), Report.next_summary <= utcnow()),
                ).order_by(publication_order(), Report.id.desc())
                .limit(self.settings.limits.model_jobs_per_cycle)
            ))
        done = failed = 0
        for report in reports:
            try:
                output, findings = self.summarizer.summarize(report.title, report.excerpts, previous_error=report.error)
            except SummaryError as exc:
                with self.db.sessions.begin() as session:
                    saved = session.get(Report, report.id)
                    saved.summary_attempts += 1
                    saved.status = "summary_retry" if saved.summary_attempts < self.settings.limits.max_attempts else "review"
                    saved.next_summary = utcnow() + timedelta(minutes=15 * saved.summary_attempts)
                    saved.error = str(exc)
                failed += 1
                log.warning("Summary verification failed for report %s: %s", report.id, exc)
                continue
            with self.db.sessions.begin() as session:
                item = session.get(Report, report.id)
                evidence_asset = None
                if item.summary_basis == "pdf":
                    evidence_asset = session.scalar(select(Asset).where(
                        Asset.report_id == item.id, Asset.role == "main", Asset.file_hash == item.content_hash,
                    ))
                elif item.summary_basis == "abstract":
                    evidence_asset = session.scalar(select(Asset).where(Asset.report_id == item.id, Asset.role == "abstract"))
                for finding in findings:
                    finding["asset_id"] = evidence_asset.id if evidence_asset else None
                    finding["source_url"] = evidence_asset.url if evidence_asset else item.url
                session.merge(Summary(
                    report_id=item.id, title_zh=output.title_zh, text_zh=output.summary_zh,
                    findings=findings, basis=item.summary_basis, generated_at=utcnow(),
                ))
                item.status = "complete"
                item.error = None
                item.next_summary = None
                preview = session.get(Notification, (item.id, "preview"))
                if preview is None:
                    preview = Notification(report_id=item.id, target="preview", status="previewed", message="")
                    session.add(preview)
                preview.message = "\n".join(filter(None, (
                    output.title_zh,
                    " | ".join(filter(None, (item.publisher, str(item.published_on or item.published_period or ""), item.version_label))),
                    "基于官方摘要" if item.summary_basis == "abstract" else "基于报告正文",
                    output.summary_zh,
                    item.url,
                )))
            done += 1
        return done, failed
