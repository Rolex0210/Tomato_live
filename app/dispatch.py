import logging
import math
import time
from .store import tx, uid, km

CANDIDATES = """
SELECT l.*, a.capacity,
 (SELECT count(*) FROM orders WHERE rider=l.rider AND status IN ('READY','PICKED_UP')) +
 (SELECT count(*) FROM offers WHERE rider=l.rider AND state='open' AND expires>:now) AS load,
 (SELECT max(expires) FROM offers WHERE order_id=:oid AND rider=l.rider) AS last_try,
 EXISTS(SELECT 1 FROM orders WHERE rider=l.rider AND status='READY'
        AND restaurant=:restaurant AND abs(lat-:lat)<0.005 AND abs(lng-:lng)<0.005) AS batch
FROM geo g CROSS JOIN locations l ON l.rowid=g.k JOIN actors a ON a.id=l.rider
WHERE g.north>=:south AND g.south<=:north AND g.east>=:west AND g.west<=:east
AND l.seen>:now-60 AND a.role='rider'
"""


def nearest(c, order, now, radius):
    a, b = order["pickup_lat"], order["pickup_lng"]
    dy = radius / 110
    dx = dy / max(1e-8, math.cos(math.radians(min(90, abs(a)+dy))))
    west, east = (b-dx, b+dx) if abs(b)+dx < 180 else (-180, 180)
    params = dict(order, oid=order["id"], now=now, south=a-dy, north=a+dy, west=west, east=east)
    choices = []
    for r in c.execute(CANDIDATES, params):
        if r["load"] >= r["capacity"]:
            continue
        distance = km(a, b, r["lat"], r["lng"])
        if distance <= radius and (not r["last_try"] or r["last_try"] < now-5):
            choices.append((r["last_try"] or 0, distance, -r["batch"], r["rider"]))
    return min(choices)[-1] if choices else None


def dispatch():
    with tx() as c:
        if not c.execute("SELECT 1 FROM jobs WHERE due<=? LIMIT 1", (time.time(),)).fetchone():
            return False
    with tx(True) as c:
        now = time.time()
        jobs = c.execute("""SELECT o.*,a.lat pickup_lat,a.lng pickup_lng FROM jobs j
            JOIN orders o ON j.order_id=o.id JOIN actors a ON o.restaurant=a.id
            WHERE due<=? ORDER BY due LIMIT 16""", (now,)).fetchall()
        # Under backlog widen search, still ranking by true distance.
        surge = c.execute("SELECT count(*) FROM jobs WHERE due<=?", (now,)).fetchone()[0] >= 10
        for order in jobs:
            oid = order["id"]
            now = time.time()
            c.execute("UPDATE offers SET state='expired' WHERE order_id=? AND state='open' AND expires<=?", (oid, now))
            if order["status"] != "READY" or order["rider"]:
                c.execute("DELETE FROM jobs WHERE order_id=?", (oid,))
                continue
            active = c.execute("SELECT expires FROM offers WHERE order_id=? AND state='open'", (oid,)).fetchone()
            if active:
                due = active[0]
            else:
                rider = nearest(c, order, now, 8 if surge else 5)
                due = time.time() + (30 if rider else 1)
                if rider:
                    c.execute("INSERT INTO offers VALUES(?,?,?,?,'open')", (uid(), oid, rider, due))
            c.execute("UPDATE jobs SET due=? WHERE order_id=?", (due, oid))
        return bool(jobs)


def worker(stop):
    while not stop.is_set():
        try:
            if not dispatch():
                stop.wait(0.15)
        except Exception:
            logging.exception("Dispatch rolled back, retrying")
            stop.wait(1)
