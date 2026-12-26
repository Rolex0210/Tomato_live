import asyncio
import json
import math
import time
from fastapi import HTTPException
from .store import km, tx


def lookup(c, oid, user):
    row = c.execute("""SELECT o.*,a.lat pickup_lat,a.lng pickup_lng FROM orders o
                       JOIN actors a ON o.restaurant=a.id WHERE o.id=?""",(oid,)).fetchone()
    if not row or (user["role"]!="admin" and row[user["role"]] != user["sub"]):
        raise HTTPException(404,"Order not found")
    return row


def snapshot(c, order):
    rider = order["rider"]
    status = order["status"]
    loc = None
    eta = 0 if status=="DELIVERED" else None
    if rider and status in ("READY","PICKED_UP"):
        r = c.execute("SELECT lat,lng,seen FROM locations WHERE rider=? AND seen>?",(rider,time.time()-60)).fetchone()
        if r:
            loc = dict(lat=r["lat"],lng=r["lng"],seen_at=r["seen"])
            start = r["lat"],r["lng"]
            end = order["lat"], order["lng"]
            pickup = order["pickup_lat"],order["pickup_lng"]
            distance = km(*start,*end) if status=="PICKED_UP" else km(*start,*pickup)+km(*pickup,*end)
            eta = math.ceil(distance*180) + (120 if status=="READY" else 0)
    return dict(id=order["id"],status=status,total=order["cents"]/100,paid=bool(order["paid"]),
                rider_id=rider,rider_location=loc,eta_seconds=eta)


def read_updates(oid, user, cursor):
    with tx() as c:
        order = lookup(c,oid,user)
        current = snapshot(c,order)
        if cursor is None:
            cursor = c.execute("SELECT max(seq) FROM events WHERE order_id=?",(oid,)).fetchone()[0]
        rows = c.execute("SELECT * FROM events WHERE order_id=? AND seq>? ORDER BY seq",(oid,cursor)).fetchall()
        return current, rows, cursor


async def stream(request, oid, user, cursor):
    previous = None
    heartbeat = 0
    while time.time()<user["exp"] and not await request.is_disconnected():
        current, rows, cursor = await asyncio.to_thread(read_updates,oid,user,cursor)
        for event in rows:
            cursor = event["seq"]
            payload = dict(id=oid,status=event["status"],rider_id=event["rider"],paid=bool(event["paid"]))
            yield f"id: {cursor}\nevent: status\ndata: {json.dumps(payload)}\n\n"
        if previous != current:
            yield f"id: {cursor}\ndata: {json.dumps(current)}\n\n"
            previous = current
        elif time.monotonic()>=heartbeat:
            yield ": heartbeat\n\n"
        heartbeat = time.monotonic()+10 if time.monotonic()>=heartbeat else heartbeat
        if current["status"] in ("CANCELLED","DELIVERED"):
            return
        await asyncio.sleep(0.5)


def support(c, oid, user, question):
    # Closed-set intent routing. Only structured tool output supplies facts.
    order = lookup(c,oid,user)
    data = snapshot(c,order)
    status = data["status"]
    reason = "NO_CONFIRMED_DELAY"
    if status=="PLACED" and not data["paid"]:
        reason = "PAYMENT_PENDING"
    elif status=="PLACED":
        reason = "RESTAURANT_ACCEPTANCE_PENDING"
    elif status=="ACCEPTED":
        reason = "PREPARING"
    elif status=="READY" and not data["rider_id"]:
        reason = "AWAITING_RIDER"
    elif status in ("READY","PICKED_UP") and not data["rider_location"]:
        reason = "LOCATION_STALE"
    answer = f"Order status is {status}."
    if data["rider_location"]:
        loc = data["rider_location"]
        answer += f" Rider at {loc['lat']}, {loc['lng']}. Estimated arrival in {data['eta_seconds']} seconds."
    if any(word in question.lower() for word in ("late","delay","why")):
        answer += " No confirmed cause of delay. Current signal: "+reason.replace("_"," ").lower()+"."
    return dict(answer=answer,delay_reason=reason,order=data)
