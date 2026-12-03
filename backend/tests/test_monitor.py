import json
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase

from fastapi.testclient import TestClient
import httpx
from sqlalchemy import func, select

from payments_monitor.api import create_app
from payments_monitor.config import load_settings
from payments_monitor.database import Candidate, Database, Delivery, Notification, Report, Summary, utcnow
from payments_monitor.delivery import Outcome, recover_interrupted_deliveries, send_preview
from payments_monitor.pipeline import Monitor
from payments_monitor.source import CmpiSource
from payments_monitor.summarizer import ChineseSummary, SummaryClient, SummaryError, validate_findings


HOST = "https://www.bis.org"
ORIGINAL = "/publications/example-cross-border-payments-original-report"
UPDATED = "/publications/example-cross-border-payments-updated-report"
UNRELATED = "/publications/example-liquidity"
TITLE = "Example cross-border payments report"
ABSTRACT = "Cross-border payments involve coordination between participants in several jurisdictions. The team conducted 12 interviews."


def publication(title, related="", text=ABSTRACT):
    related_html = f'<a href="{related}">Linked publication</a>' if related else ""
    return f"""
    <h1 class="hero-publication__heading">{title}</h1>
    <article>
      <section>
        <div class="publication-sidebar">
          <h6 class="publication-sidebar__heading">Series</h6><div>CPMI Papers</div>
          <h6 class="publication-sidebar__heading">Date Published</h6><div>26 February 2026</div>
        </div>
        <div class="text__component"><p>{text}</p>{related_html}</div>
      </section>
      <section><h2>Additional files</h2><a href="/publications/example-annex.pdf">Technical annex</a></section>
    </article>
    """


class MonitorTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = load_settings()
        self.settings = base.model_copy(update={
            "data_dir": Path(directory.name), "schedule": False, "llm_api_key": "unit-test-only",
            "llm_base_url": "https://api.example.test",
        })
        self.db = Database(self.settings.data_dir)
        self.db.initialize(self.settings.data_dir)
        self.addCleanup(self.db.engine.dispose)
        self.requests = 0
        self.system_prompt = ""
        self.model_number = 12
        source_client = httpx.Client(transport=httpx.MockTransport(self.get))
        model_client = httpx.Client(transport=httpx.MockTransport(self.post))
        self.addCleanup(source_client.close)
        self.addCleanup(model_client.close)
        self.monitor = Monitor(
            self.settings, self.db,
            CmpiSource(self.settings, source_client), SummaryClient(self.settings, model_client)
        )

    def get(self, request):
        path = request.url.path
        template = {
            ORIGINAL: publication(TITLE + " - original report", UPDATED),
            UPDATED: publication(TITLE + " - updated report", ORIGINAL),
            UNRELATED: publication("Liquidity requirements", text="A paper about bank liquidity."),
        }.get(path)
        return httpx.Response(200, html=template) if template else httpx.Response(404)

    def post(self, request):
        self.requests += 1
        payload = json.loads(request.content)
        self.system_prompt = payload["messages"][0]["content"]
        content = json.loads(payload["messages"][1]["content"])
        quote = next(item["text"] for item in content["excerpts"] if "12 interviews" in item["text"])
        summary = {
            "title_zh": "跨境支付研究报告",
            "summary_zh": "报告讨论跨境支付参与方之间的协作。",
            "findings": [{"text": f"研究团队进行了 {self.model_number} 次访谈。", "ref": 1, "quote": quote}],
        }
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(summary)}}]})

    def count(self, entity):
        with self.db.sessions() as session:
            return session.scalar(select(func.count()).select_from(entity))

    def test_versions_attachments_search_and_idempotency(self):
        urls = [HOST + UPDATED, HOST + ORIGINAL, HOST + UNRELATED]
        first = self.monitor.run(urls)
        self.assertEqual(first["summarized"], 2)
        self.assertEqual(self.count(Report), 2)
        self.assertEqual(self.count(Summary), 2)
        self.assertEqual(self.count(Notification), 2)
        second = self.monitor.run(urls)
        self.assertEqual(second["summarized"], 0)
        self.assertEqual(self.requests, 2)
        self.assertEqual(self.count(Notification), 2)
        with self.db.sessions() as session:
            self.assertEqual(session.scalar(select(Candidate.status).where(Candidate.url == HOST + UNRELATED)), "skipped")
            self.assertEqual(session.scalar(select(Notification.status).limit(1)), "previewed")

        # Instantiate a fresh application on the same SQLite database after processing.
        with TestClient(create_app(self.settings)) as client:
            response = client.get("/api/reports", params={"q": "跨境", "report_type": "report", "page_size": 1}).json()
            self.assertEqual(response["total"], 2)
            self.assertEqual(len(response["items"]), 1)
            result = client.get(f'/api/reports/{response["items"][0]["id"]}').json()
            self.assertEqual(result["summary_basis"], "abstract")
            self.assertEqual(len(result["related_versions"]), 1)
            self.assertEqual(result["assets"][0]["role"], "attachment")
            self.assertEqual(result["findings"][0]["source_url"], result["publication_url"])
            self.assertEqual(client.get("/api/reports/999").status_code, 404)
            self.assertEqual(client.get("/api/reports?page_size=101").status_code, 422)

    def test_unverified_finding_retries_without_duplicate_preview(self):
        self.model_number = 13
        self.assertEqual(self.monitor.run([HOST + UPDATED])["errors"], 1)
        self.assertEqual(self.count(Summary), 0)
        self.assertEqual(self.count(Notification), 0)
        with self.db.sessions.begin() as session:
            report = session.scalar(select(Report))
            self.assertEqual(report.status, "summary_retry")
            report.next_summary = utcnow()
        self.model_number = 12
        self.assertEqual(self.monitor.run(summaries_only=True)["summarized"], 1)
        self.assertIn("上一轮未通过数字或单位核验", self.system_prompt)
        self.assertEqual(self.monitor.run(summaries_only=True)["summarized"], 0)
        self.assertEqual(self.count(Notification), 1)

    def test_simulated_delivery_retry_and_ambiguous_recovery(self):
        self.monitor.run([HOST + ORIGINAL])
        with self.db.sessions() as session:
            report_id = session.scalar(select(Report.id))
        results = iter([Outcome.REJECTED, Outcome.ACCEPTED])
        sender = lambda _message: next(results)
        self.assertEqual(send_preview(self.db, report_id, "simulator", sender, max_attempts=3), "retry")
        with self.db.sessions.begin() as session:
            session.get(Delivery, (report_id, "simulator")).retry_at = utcnow()
        self.assertEqual(send_preview(self.db, report_id, "simulator", sender, max_attempts=3), "sent")
        self.assertEqual(send_preview(self.db, report_id, "simulator", sender, max_attempts=3), "sent")
        self.assertEqual(
            send_preview(self.db, report_id, "simulated-timeout", lambda _message: Outcome.UNKNOWN, max_attempts=3),
            "review",
        )
        with self.db.sessions.begin() as session:
            session.add(Delivery(report_id=report_id, channel="interrupted", status="sending", attempts=1))
        recover_interrupted_deliveries(self.db)
        self.assertEqual(send_preview(self.db, report_id, "interrupted", sender, max_attempts=3), "review")

    def test_summary_rejects_a_changed_currency(self):
        source = "The reference fee was USD 12 million; the comparison period was 2025."
        excerpts = [{"ref": 1, "text": source, "page": 7, "section": None}]
        summary = ChineseSummary.model_validate({
            "title_zh": "跨境支付报告",
            "summary_zh": "报告对比了跨境支付成本。",
            "findings": [{"text": "参考费用为 12 百万欧元。", "quote": source, "ref": 1}],
        })
        with self.assertRaisesRegex(SummaryError, "units"):
            validate_findings(summary, TITLE, excerpts)
        summary.findings[0].text = "参考费用为 12 百万美元。"
        self.assertEqual(validate_findings(summary, TITLE, excerpts)[0]["pdf_page"], 7)
