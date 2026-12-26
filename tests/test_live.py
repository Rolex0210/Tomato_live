import json
import os
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import httpx
import uvicorn

from app.main import app
from app.tracking import stream
from simulate import signed


class LiveTest(unittest.TestCase):
    def test_sse_and_disconnect(self):
        closed = threading.Event()

        async def observed(*args):
            try:
                async for block in stream(*args):
                    yield block
            finally:
                closed.set()

        with tempfile.TemporaryDirectory() as folder, patch.dict(
            os.environ, DB_PATH=folder+"/live.db", JWT_SECRET="k"*40,
            WEBHOOK_SECRET="whsec_aiopen_r2_test", EVAL_ENABLED="1"
        ), patch("app.main.stream", observed), socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            server = uvicorn.Server(uvicorn.Config(app,log_level="error",ws="none"))
            thread = threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
            thread.start()
            try:
                for _ in range(100):
                    if server.started:
                        break
                    time.sleep(.05)
                self.assertTrue(server.started)
                with httpx.Client(base_url=f"http://127.0.0.1:{sock.getsockname()[1]}/api/",
                                  timeout=4,trust_env=False) as client:
                    self.exercise(client,closed)
            finally:
                server.should_exit = True
                thread.join(6)
                self.assertFalse(thread.is_alive())

    def exercise(self,client,closed):
        near = dict(lat=0,lng=0)
        actors = client.post("eval/actors",json=dict(riders=1,restaurants=1,customers=1,near=near)).json()
        rider, shop, buyer = [actors[k][0] for k in ("riders","restaurants","customers")]

        def headers(actor):
            return {"Authorization":"Bearer "+actor["token"]}

        def post(actor,path,data):
            return client.post(path,headers=headers(actor),json=data).raise_for_status().json()

        location = "riders/"+rider["id"]+"/location"
        post(rider,location,near)
        order = client.post("orders",headers={**headers(buyer),"Idempotency-Key":"live"},
                            json=dict(total=1,restaurant_id=shop["id"],dropoff=dict(lat=0,lng=.02))).json()
        oid = order["id"]
        path = "orders/"+oid
        client.post("payments/webhook",**signed(dict(id="live",type="payment.succeeded",
                                                   data=dict(order_id=oid,amount=1)))).raise_for_status()
        for status in ("ACCEPTED","READY"):
            post(shop,path+"/status",dict(status=status))
        offers = "riders/"+rider["id"]+"/offers"
        for _ in range(50):
            found = client.get(offers,headers=headers(rider)).json()["offers"]
            if found:
                break
            time.sleep(.05)
        post(rider,offers+"/"+found[0]["offer_id"]+"/accept",{})
        with client.stream("GET",path+"/track",headers=headers(buyer)) as response:
            self.assertIn("text/event-stream",response.headers["content-type"])
            lines = response.iter_lines()
            first = next(lines)
            self.assertTrue(first.startswith("id: "))
            cursor = first[4:]
            records = (json.loads(line[6:]) for line in lines if line.startswith("data: "))
            initial = next(records)
            self.assertEqual(initial["status"],"READY")
            post(rider,path+"/status",dict(status="PICKED_UP"))
            self.assertEqual(next(records)["status"],"PICKED_UP")
            picked = next(records)
            self.assertLess(picked["eta_seconds"],initial["eta_seconds"])
            post(rider,location,dict(lat=0,lng=.01))
            moved = next(records)
            self.assertEqual(moved["rider_location"]["lng"],.01)
            self.assertLess(moved["eta_seconds"],picked["eta_seconds"])
        self.assertTrue(closed.wait(3))
        post(rider,path+"/status",dict(status="DELIVERED"))
        replay = client.get(path+"/track",headers={**headers(buyer),"Last-Event-ID":cursor})
        self.assertIn("PICKED_UP",replay.text)
        self.assertIn("DELIVERED",replay.text)
