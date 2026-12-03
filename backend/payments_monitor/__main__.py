import argparse
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from sqlalchemy import select

from .api import clients
from .config import load_settings
from .database import Database, Notification, Report
from .pipeline import Monitor
from .source import SourceError
from .sources import build_sources
from .summarizer import SummaryClient


def main() -> int:
    parser = argparse.ArgumentParser(description="国际支付报告监测")
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect", help="运行一次采集")
    collect.add_argument("--url", action="append", help="指定官方报告发布页，可重复")
    collect.add_argument("--source", help="仅运行指定来源，例如 bis-cpmi、fsb 或 imf")
    collect.add_argument("--dry-run", action="store_true", help="使用临时数据库并跳过模型调用")
    summarize = commands.add_parser("summarize", help="继续处理数据库中待生成摘要的报告")
    summarize.add_argument("--retry-reviewed", action="store_true", help="重新尝试已达到重试上限的摘要")
    summarize.add_argument("--source", help="仅处理指定来源的报告")
    previews = commands.add_parser("previews", help="查看本地通知预览")
    previews.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    settings = load_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.command == "summarize" and not settings.llm_configured:
        parser.error("请先设置 LLM_BASE_URL、LLM_MODEL 和 LLM_API_KEY")
    if args.command == "collect" and args.dry_run:
        with TemporaryDirectory(prefix="payments-monitor-") as directory:
            dry_settings = settings.model_copy(update={"data_dir": Path(directory), "llm_api_key": ""})
            return execute(dry_settings, args)
    return execute(settings, args)


def execute(settings, args) -> int:
    db = Database(settings.data_dir)
    db.initialize(settings.data_dir)
    try:
        if args.command == "previews":
            with db.sessions() as session:
                messages = session.scalars(select(Notification).join(Report, Report.id == Notification.report_id)
                    .where(Notification.target == "preview", Report.status != "excluded")
                    .order_by(Notification.created_at.desc(), Notification.report_id.desc())
                    .limit(max(1, min(args.limit, 100))))
                print(json.dumps([
                    {"report_id": item.report_id, "status": item.status, "message": item.message}
                    for item in messages
                ], ensure_ascii=False, indent=2))
            return 0
        source_http, model_http = clients(settings)
        with source_http, model_http:
            sources = build_sources(settings, source_http)
            selected = getattr(args, "source", None)
            urls = getattr(args, "url", None)
            if selected:
                sources = [source for source in sources if source.config.key == selected]
                if not sources:
                    logging.error("Unknown source: %s", selected)
                    return 2
            grouped_urls = {}
            for url in urls or []:
                matching = [source for source in sources if urlsplit(url).hostname in source.hosts]
                if len(matching) != 1:
                    logging.error("Select a source for the URL with --source when needed")
                    return 2
                grouped_urls.setdefault(matching[0].config.key, []).append(url)
            if urls:
                sources = [source for source in sources if source.config.key in grouped_urls]
            summarizer = SummaryClient(settings, model_http)
            results = {}
            try:
                for source in sources:
                    monitor = Monitor(settings, db, source, summarizer)
                    results[source.config.key] = monitor.run(
                        grouped_urls.get(source.config.key),
                        summaries_only=args.command == "summarize",
                        retry_reviewed=getattr(args, "retry_reviewed", False),
                    )
            except SourceError as exc:
                logging.error("%s", exc)
                return 2
        print(json.dumps(results, ensure_ascii=False))
        return 1 if any(stats["errors"] or stats["busy"] for stats in results.values()) else 0
    finally:
        db.engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
