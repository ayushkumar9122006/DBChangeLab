import json

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db import activity, cache, get_session
from app.models import Customer, Order, OrderItem
from app.tasks import send_receipt

app = FastAPI(title="Demo Shop orders")
router = APIRouter(prefix="/orders")

CUSTOMER_TOTALS = """
    SELECT c.id, c.email, SUM(o.total) AS lifetime_value
    FROM customers c JOIN orders o ON o.customer_id = c.id
    WHERE o.status = 'paid'
    GROUP BY c.id, c.email
"""


@router.get("/{order_id}")
def get_order(order_id: int, session: Session = Depends(get_session)):
    cached = cache.get(f"order:{order_id}")
    if cached:
        return json.loads(cached)
    order = session.scalars(select(Order).where(Order.id == order_id)).first()
    if order is None:
        raise HTTPException(404)
    body = {"id": order.id, "status": order.status, "total": str(order.total)}
    cache.setex(f"order:{order_id}", 300, json.dumps(body))
    return body


@router.post("")
def create_order(payload: dict, session: Session = Depends(get_session)):
    if cache.incr(f"ratelimit:orders:{payload['customer_id']}") > 20:
        raise HTTPException(429)
    order = Order(customer_id=payload["customer_id"], total=payload["total"])
    session.add(Order(customer_id=payload["customer_id"], total=payload["total"]))
    for item in payload["items"]:
        session.add(OrderItem(order_id=order.id, product_sku=item["sku"], quantity=item["qty"],
                              unit_price=item["price"]))
    session.commit()
    activity.insert_one({"type": "order_created", "order_id": order.id, "customer_id": order.customer_id})
    send_receipt.delay(order.id)
    return {"id": order.id}


@router.post("/{order_id}/cancel")
def cancel_order(order_id: int, session: Session = Depends(get_session)):
    session.execute(
        text("UPDATE orders SET status = 'cancelled' WHERE id = :id AND status = 'pending'"),
        {"id": order_id},
    )
    session.commit()
    cache.delete(f"order:{order_id}")
    return {"id": order_id, "status": "cancelled"}


@app.get("/customers/top")
def top_customers(session: Session = Depends(get_session)):
    rows = session.execute(text(CUSTOMER_TOTALS)).all()
    return [dict(row._mapping) for row in rows]


@app.get("/customers/{customer_id}/activity")
def customer_activity(customer_id: int):
    return list(activity.find({"customer_id": customer_id}, {"_id": 0}).limit(50))


@app.get("/customers/{customer_id}")
def get_customer(customer_id: int, session: Session = Depends(get_session)):
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(404)
    return {"id": customer.id, "email": customer.email, "name": customer.full_name}


app.include_router(router)
