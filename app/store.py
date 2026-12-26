import math
import os
import sqlite3
import threading
from contextlib import closing, contextmanager, nullcontext
from collections import deque
from pathlib import Path
from uuid import uuid4


def uid():
    return uuid4().hex


def connect(*, shared=False):
    c = sqlite3.connect(os.getenv("DB_PATH", "tomato.db"), isolation_level=None, timeout=10, check_same_thread=not shared)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def migrate():
    c = connect()
    try:
        c.execute("PRAGMA journal_mode=WAL")
        version = c.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            c.executescript(Path(__file__).with_name("001.sql").read_text())
        elif version != 1:
            raise RuntimeError("Unsupported database schema")
    finally:
        c.close()


_pool_lock = threading.Lock()
_pools = {}


@contextmanager
def server_pool():
    """Keep idle connections only during server lifespan, with exclusive leases."""
    path = os.getenv("DB_PATH", "tomato.db")
    idle = []
    with _pool_lock:
        if path in _pools:
            raise RuntimeError("Database pool already running")
        _pools[path] = idle
    try:
        yield
    finally:
        with _pool_lock:
            del _pools[path]
        for db in idle:
            db.close()


@contextmanager
def lease():
    path = os.getenv("DB_PATH", "tomato.db")
    with _pool_lock:
        idle = _pools.get(path)
        db = idle.pop() if idle else None
    if idle is None:
        with closing(connect()) as db:
            yield db
        return
    if db is None:
        db = connect(shared=True)
    try:
        yield db
    finally:
        with _pool_lock:
            if _pools.get(path) is idle and len(idle) < 32 and not db.in_transaction:
                idle.append(db)
            else:
                db.close()


_local = threading.local()
_writers = deque()
_gate = threading.Condition()


@contextmanager
def writer_turn():
    # SQLite busy retries alone can starve individual writers under sustained load.
    ticket = object()
    with _gate:
        _writers.append(ticket)
    try:
        with _gate:
            _gate.wait_for(lambda: _writers[0] is ticket)
        yield
    finally:
        with _gate:
            _writers.remove(ticket)
            _gate.notify_all()


@contextmanager
def tx(write=False):
    # Thread state must never retain an open SQLite handle.
    if getattr(_local, "active", False):
        raise RuntimeError("Nested transactions are unsupported")
    _local.active = True
    try:
        with writer_turn() if write else nullcontext():
            # Commit or roll back before releasing the exclusive lease.
            with lease() as c, c:
                c.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield c
    finally:
        _local.active = False


def km(a, b, x, y):
    rad = math.radians
    h = (math.sin(rad(x-a)/2)**2 +
         math.cos(rad(a))*math.cos(rad(x))*math.sin(rad(y-b)/2)**2)
    return 12742 * math.asin(min(1, math.sqrt(h)))
