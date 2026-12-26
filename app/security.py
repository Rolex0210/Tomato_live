import hmac
import os
import re
import time
from collections import OrderedDict
from threading import Lock

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from .store import tx, uid

bearer = HTTPBearer(auto_error=False)
buckets = OrderedDict()
lock = Lock()


def configure():
    if len(os.getenv("JWT_SECRET","").encode()) < 32:
        raise RuntimeError("Set JWT_SECRET to at least 32 random bytes")
    if not os.getenv("WEBHOOK_SECRET"):
        raise RuntimeError("Set WEBHOOK_SECRET")
    if os.getenv("EVAL_ENABLED") != "1" and os.environ["WEBHOOK_SECRET"] == "whsec_aiopen_r2_test":
        raise RuntimeError("Test webhook secret requires EVAL_ENABLED=1")


def token(actor, role):
    return jwt.encode(dict(sub=actor, role=role, exp=int(time.time())+86400,
                           iss="tomato-live"), os.environ["JWT_SECRET"], algorithm="HS256")


def limit(key, maximum):
    with lock:
        now = time.monotonic()
        start, n = buckets.pop(key, (now,0))
        if now-start >= 60:
            start, n = now, 0
        buckets[key] = (start, n+1)
        if len(buckets)>20000:
            buckets.popitem(last=False)
        if n >= maximum:
            raise HTTPException(429,"Rate limit exceeded")


def auth(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    if not credentials:
        raise HTTPException(401,"Bearer token required")
    try:
        claims = jwt.decode(credentials.credentials, os.environ["JWT_SECRET"], algorithms=["HS256"],
                            issuer="tomato-live", options={"require":["sub","role","exp"]})
    except jwt.InvalidTokenError:
        raise HTTPException(401,"Invalid token")
    with tx() as c:
        if not c.execute("SELECT 1 FROM actors WHERE id=? AND role=?", (claims["sub"],claims["role"])).fetchone():
            raise HTTPException(401,"Unknown actor")
    limit(claims["sub"], 1800)
    return claims


def verify(raw, signature):
    match = re.fullmatch(r"t=([0-9]{1,12}),v1=([a-fA-F0-9]{64})",signature)
    if not match or abs(int(time.time())-int(match[1])) > 300:
        raise HTTPException(401,"Invalid or stale signature")
    digest = hmac.digest(os.environ["WEBHOOK_SECRET"].encode(),match[1].encode()+b"."+raw,"sha256")
    if not hmac.compare_digest(digest,bytes.fromhex(match[2])):
        raise HTTPException(401,"Invalid or stale signature")


def provision(c, role, capacity=1, lat=None, lng=None):
    actor = uid()
    c.execute("INSERT INTO actors VALUES(?,?,?,?,?)",(actor,role,capacity,lat,lng))
    result = dict(id=actor,token=token(actor,role))
    if role=="rider":
        result["capacity"] = capacity
    return result
