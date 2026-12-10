import os
from datetime import UTC, datetime, timedelta

from celery import Celery
from sqlalchemy import delete, update

from app.db import SessionLocal, activity, cache
from app.models import Order

celery_app = Celery("demo_orders", broker=os.environ.get("DEMO_REDIS_URL", "redis://localhost:6379/1"))


@celery_app.task(name="orders.send_receipt")
def send_receipt(order_id: int) -> None:
    with SessionLocal() as session:
        order = session.get(Order, order_id)
        if order is None:
            return
        activity.insert_one({"type": "receipt_sent", "order_id": order_id})


@celery_app.task(name="orders.expire_pending")
def expire_pending_orders() -> int:
    cutoff = datetime.now(UTC) - timedelta(hours=24)
    with SessionLocal() as session:
        result = session.execute(
            update(Order).where(Order.status == "pending", Order.created_at < cutoff).values(status="expired")
        )
        session.commit()
    cache.delete("stats:pending_orders")
    return result.rowcount


@celery_app.task(name="orders.purge_activity")
def purge_old_activity() -> None:
    cutoff = datetime.now(UTC) - timedelta(days=90)
    activity.delete_many({"created_at": {"$lt": cutoff}})
    with SessionLocal() as session:
        session.execute(delete(Order).where(Order.status == "expired", Order.created_at < cutoff))
        session.commit()
