import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from app.store import migrate, tx


class ConnectionLifetime(unittest.TestCase):
    def test_handles_closed_before_directory_cleanup(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(
            os.environ, DB_PATH=os.path.join(folder, "handles.db")
        ):
            migrate()
            with tx(True) as writer:
                writer.execute("CREATE TABLE probe (value INTEGER)")
            with self.assertRaises(sqlite3.ProgrammingError):
                writer.execute("SELECT 1")

            with self.assertRaisesRegex(RuntimeError, "abort"):
                with tx(True) as failed:
                    failed.execute("INSERT INTO probe VALUES (1)")
                    raise RuntimeError("abort")
            with self.assertRaises(sqlite3.ProgrammingError):
                failed.execute("SELECT 1")

            with tx() as reader:
                self.assertEqual(reader.execute("SELECT count(*) FROM probe").fetchone()[0], 0)
            with self.assertRaises(sqlite3.ProgrammingError):
                reader.execute("SELECT 1")

    def test_worker_connection_closed_on_server_shutdown(self):
        from concurrent.futures import ThreadPoolExecutor
        from app.store import server_pool

        def request():
            with tx() as db:
                db.execute("SELECT 1").fetchone()
                return db

        with tempfile.TemporaryDirectory() as folder, patch.dict(
            os.environ, DB_PATH=os.path.join(folder, "pool.db")
        ), ThreadPoolExecutor(1) as worker:
            migrate()
            with server_pool():
                db = worker.submit(request).result()
                self.assertIs(worker.submit(request).result(), db)
            with self.assertRaises(sqlite3.ProgrammingError):
                worker.submit(db.execute, "SELECT 1").result()
