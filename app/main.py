import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from threading import Event, Thread

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse, RedirectResponse
from starlette.exceptions import HTTPException as HTTPError
from pydantic import ValidationError

from .dispatch import worker
from .models import Actors, Change, Create, Payment, Point, Question
from .security import auth, configure, limit, provision, verify
from .store import migrate, server_pool, tx, uid
from .tracking import lookup, snapshot, stream, support


@asynccontextmanager
async def lifespan(app):
    configure()
    migrate()
    with server_pool():
        stop = Event()
        thread = Thread(target=worker,args=(stop,),daemon=True)
        thread.start()
        app.state.worker = thread
        try:
            yield
        finally:
            stop.set()
            await asyncio.to_thread(thread.join)


app = FastAPI(title="Tomato Live",lifespan=lifespan)


@app.exception_handler(HTTPError)
@app.exception_handler(RequestValidationError)
@app.exception_handler(Exception)
async def error(request, exc):
    code, message = 500, "Internal error"
    if isinstance(exc, HTTPError):
        code, message = exc.status_code, exc.detail
    elif isinstance(exc, RequestValidationError):
        code, message = 422, "Invalid input at " + ".".join(map(str,exc.errors()[0]["loc"]))
    return JSONResponse({"error":{"code":code,"message":message}},status_code=code)


@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/docs")


@app.get("/health")
def health():
    with tx() as c:
        c.execute("SELECT 1 FROM jobs LIMIT 1")
    if not app.state.worker.is_alive():
        raise HTTPException(503,"Worker down")
    return {"status":"ok"}


@app.post("/api/eval/actors")
def actors(body: Actors, request: Request):
    if os.getenv("EVAL_ENABLED")!="1":
        raise HTTPException(404,"Disabled")
    limit(("eval",request.client.host if request.client else ""),60)
    with tx(True) as c:
        return {group:[provision(c,group[:-1],body.rider_capacity,body.near.lat,body.near.lng)
                       for _ in range(getattr(body,group))]
                for group in ("riders","restaurants","customers")}


@app.post("/api/orders",status_code=201)
def create(body: Create,user=Depends(auth),idempotency_key: str=Header(min_length=1,max_length=128,pattern=r"^\S+$")):
    if user["role"]!="customer":
        raise HTTPException(403,"Customer required")
    customer = user["sub"]
    payload = json.dumps(body.model_dump(),default=lambda d:format(d.normalize(),"f"),sort_keys=True)
    with tx(True) as c:
        row = c.execute("SELECT * FROM orders WHERE customer=? AND idem=?",(customer,idempotency_key)).fetchone()
        if row:
            if row["payload"]!=payload:
                raise HTTPException(409,"Key reused with different payload")
            oid = row["id"]
        else:
            if not c.execute("SELECT 1 FROM actors WHERE role='restaurant' AND id=?",(body.restaurant_id,)).fetchone():
                raise HTTPException(404,"Restaurant not found")
            oid = uid()
            c.execute("""INSERT INTO orders(id,customer,restaurant,idem,payload,cents,lat,lng,created)
                         VALUES(?,?,?,?,?,?,?,?,?)""",(oid,customer,body.restaurant_id,idempotency_key,payload,
                         int(body.total*100),body.delivery_location.lat,body.delivery_location.lng,time.time()))
        return snapshot(c,lookup(c,oid,user))


@app.get("/api/orders/{id}")
def get_order(id: str,user=Depends(auth)):
    with tx() as c:
        return snapshot(c,lookup(c,id,user))


@app.post("/api/orders/{id}/status")
def change(id: str,body: Change,user=Depends(auth)):
    transitions = {"ACCEPTED":("PLACED","restaurant"),"READY":("ACCEPTED","restaurant"),
                   "PICKED_UP":("READY","rider"),"DELIVERED":("PICKED_UP","rider")}
    with tx(True) as c:
        order = lookup(c,id,user)
        target = body.status
        if target=="CANCELLED":
            if user["role"]=="rider":
                raise HTTPException(403,"Cannot cancel")
            if order["status"] not in ("PLACED","ACCEPTED","READY"):
                raise HTTPException(409,"Cannot cancel now")
            c.execute("UPDATE orders SET status='CANCELLED',rider=NULL WHERE id=?",(id,))
        else:
            source, role = transitions[target]
            if user["role"] not in (role,"admin"):
                raise HTTPException(403,"Wrong role")
            if order["status"]!=source or not order["paid"] or (role=="rider" and not order["rider"]):
                raise HTTPException(409,"Invalid transition, unpaid or unassigned")
            c.execute("UPDATE orders SET status=? WHERE id=?",(target,id))
        return snapshot(c,lookup(c,id,user))


def own_rider(id,user):
    if user["role"]!="rider" or user["sub"]!=id:
        raise HTTPException(403,"Wrong rider")


@app.post("/api/riders/{id}/location")
def ping(id: str,body: Point,user=Depends(auth)):
    own_rider(id,user)
    with tx(True) as c:
        c.execute("""INSERT INTO locations(rider,lat,lng,seen) VALUES(?,?,?,?) ON CONFLICT(rider) DO UPDATE SET
                     lat=excluded.lat,lng=excluded.lng,seen=excluded.seen""",(id,body.lat,body.lng,time.time()))
    return {"ok":True}


@app.get("/api/riders/{id}/offers")
def offers(id: str,user=Depends(auth)):
    own_rider(id,user)
    with tx() as c:
        rows = c.execute("""SELECT id offer_id,order_id FROM offers WHERE rider=?
                         AND state='open' AND expires>? ORDER BY expires""",(id,time.time()))
        return {"offers":[dict(r) for r in rows]}


@app.post("/api/riders/{id}/offers/{offerId}/accept")
def accept(id: str,offerId: str,user=Depends(auth)):
    own_rider(id,user)
    with tx(True) as c:
        now = time.time()
        offer = c.execute("SELECT * FROM offers WHERE id=? AND rider=?",(offerId,id)).fetchone()
        if not offer:
            raise HTTPException(404,"Offer not found")
        if offer["state"]!="open" or offer["expires"]<=now:
            raise HTTPException(409,"Offer no longer open")
        if not c.execute("SELECT 1 FROM locations WHERE rider=? AND seen>?",(id,now-60)).fetchone():
            raise HTTPException(409,"Offline")
        oid = offer["order_id"]
        c.execute("UPDATE offers SET state='taken' WHERE id=?",(offerId,))
        updated = c.execute("""UPDATE orders SET rider=? WHERE id=? AND status='READY' AND rider IS NULL
          AND (SELECT count(*) FROM orders WHERE rider=? AND status IN ('READY','PICKED_UP'))
          < (SELECT capacity FROM actors WHERE id=?)""",(id,oid,id,id))
        if not updated.rowcount:
            raise HTTPException(409,"Order unavailable or rider full")
        return snapshot(c,lookup(c,oid,user))


def pay(event):
    with tx(True) as c:
        oid = event.data.order_id
        if c.execute("SELECT 1 FROM payments WHERE id=?",(event.id,)).fetchone():
            raise HTTPException(409,"Duplicate event")
        changed = c.execute("""UPDATE orders SET paid=1 WHERE id=? AND cents=? AND paid=0
                               AND status='PLACED'""",(oid,int(event.data.amount*100)))
        if not changed.rowcount:
            raise HTTPException(409,"Payment not applicable")
        c.execute("INSERT INTO payments VALUES(?,?)",(event.id,oid))
    return {"received":True}


@app.post("/api/payments/webhook",openapi_extra={"requestBody":{"required":True,"content":{
    "application/json":{"schema":{"example":{"id":"evt1","type":"payment.succeeded",
                                             "data":{"order_id":"order-id","amount":12.5}}}}}}})
async def webhook(request: Request,x_signature: str=Header()):
    raw = await request.body()
    verify(raw,x_signature)
    try:
        event = Payment.model_validate_json(raw)
    except ValidationError:
        raise HTTPException(422,"Invalid payment")
    return await asyncio.to_thread(pay,event)


@app.get("/api/orders/{id}/track",response_class=StreamingResponse)
def track(id: str,request: Request,user=Depends(auth),last_event_id: int | None=Header(None,ge=0,le=2**63-1)):
    if user["role"] not in ("customer","admin"):
        raise HTTPException(403,"Customer required")
    with tx() as c:
        lookup(c,id,user)
        if last_event_id and not c.execute("SELECT 1 FROM events WHERE order_id=? AND seq=?",(id,last_event_id)).fetchone():
            raise HTTPException(400,"Unknown event cursor")
    return StreamingResponse(stream(request,id,user,last_event_id),media_type="text/event-stream",
                             headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})


@app.post("/api/support/ask")
def ask(body: Question,user=Depends(auth)):
    if user["role"] not in ("customer","admin"):
        raise HTTPException(403,"Customer required")
    limit(("ask",user["sub"]),60)
    with tx() as c:
        return support(c,body.order_id,user,body.question)


@app.get("/api/riders/{id}/route")
def route(id: str, user=Depends(auth)):
    """Group nearby dropoffs into pairs sharing one pickup."""
    from .store import km
    own_rider(id,user)
    with tx() as c:
        remaining = c.execute("""SELECT o.*,a.lat pickup_lat,a.lng pickup_lng FROM orders o
            JOIN actors a ON o.restaurant=a.id WHERE rider=? AND status IN ('READY','PICKED_UP')
            ORDER BY status,created,id""",(id,)).fetchall()
    routes = []
    while remaining:
        first = remaining.pop(0)
        def gap(other):
            return km(first["lat"],first["lng"],other["lat"],other["lng"])
        pair = [first]
        compatible = [other for other in remaining if other["restaurant"]==first["restaurant"]
                      and other["status"]==first["status"] and gap(other)<=1]
        if compatible:
            second = min(compatible,key=gap)
            remaining.remove(second)
            pair.append(second)
        pickup = first["pickup_lat"],first["pickup_lng"]
        pair.sort(key=lambda row: km(*pickup,row["lat"],row["lng"]))
        routes.append(dict(restaurant_id=first["restaurant"],pickup_required=first["status"]=="READY",
                           stops=[dict(order_id=r["id"],lat=r["lat"],lng=r["lng"]) for r in pair]))
    return {"routes":routes}
