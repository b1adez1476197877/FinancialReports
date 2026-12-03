from collections.abc import Callable
from datetime import timedelta
from enum import Enum

from sqlalchemy import update

from .database import Database, Delivery, Notification, utcnow


class Outcome(Enum):
    ACCEPTED = "sent"
    REJECTED = "retry"
    UNKNOWN = "review"


def send_preview(
    db: Database, report_id: int, channel: str, send: Callable[[str], Outcome], *, max_attempts: int
) -> str:
    """Attempt delivery through an injected channel. V1 tests inject a simulator."""
    with db.sessions.begin() as session:
        preview = session.get(Notification, (report_id, "preview"))
        if preview is None:
            raise ValueError("The report has no notification preview")
        delivery = session.get(Delivery, (report_id, channel))
        if delivery is None:
            delivery = Delivery(report_id=report_id, channel=channel)
            session.add(delivery)
            session.flush()
        if delivery.status not in {"pending", "retry"} or (delivery.retry_at and delivery.retry_at > utcnow()):
            return delivery.status
        delivery.status = "sending"
        delivery.attempts += 1
        attempts, message = delivery.attempts, preview.message
    try:
        outcome = send(message)
    except (TimeoutError, OSError):
        outcome = Outcome.UNKNOWN
    with db.sessions.begin() as session:
        delivery = session.get(Delivery, (report_id, channel))
        delivery.status = "failed" if outcome is Outcome.REJECTED and attempts >= max_attempts else outcome.value
        delivery.retry_at = utcnow() + timedelta(minutes=attempts * 15) if delivery.status == "retry" else None
        return delivery.status


def recover_interrupted_deliveries(db: Database) -> None:
    with db.sessions.begin() as session:
        session.execute(update(Delivery).where(Delivery.status == "sending").values(status="review"))
