"""Run only against an isolated evaluation instance. Creates real test records."""
import argparse
import hmac
import json
import os
import time
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx


def signed(event, timestamp=None):
    body = json.dumps(event).encode()
    stamp = str(int(time.time()) if timestamp is None else timestamp)
    digest = hmac.digest(os.environ["WEBHOOK_SECRET"].encode(),stamp.encode()+b"."+body,"sha256")
    return dict(content=body,headers={"Content-Type":"application/json","X-Signature":f"t={stamp},v1={digest.hex()}"})


def simulate(url, count):
    start = time.monotonic()
    near = {"lat":28.61,"lng":77.2}
    with httpx.Client(base_url=url+"/api/",timeout=20,trust_env=False) as client, ThreadPoolExecutor(16) as pool:
        def call(actor, path, body=None, key=None):
            headers = {"Authorization":"Bearer "+actor["token"]}
            if key:
                headers["Idempotency-Key"] = key
            r = client.request("GET" if body is None else "POST",path,json=body,headers=headers)
            return r.raise_for_status().json()

        group = client.post("eval/actors",json=dict(near=near,riders=100,customers=10,restaurants=1,
                                                 rider_capacity=2)).raise_for_status().json()
        riders = group["riders"]
        shop = group["restaurants"][0]
        stop = threading.Event()
        failures = []

        def move(tick):
            def ping(pair):
                i,rider = pair
                call(rider,f"riders/{rider['id']}/location",dict(lat=28.61+i*0.0001,lng=77.2+tick*0.0002))
            with ThreadPoolExecutor(6) as movers:
                list(movers.map(ping,enumerate(riders)))

        def moving():
            tick = 1
            while not stop.wait(5):
                try:
                    move(tick)
                    tick += 1
                except Exception as exc:
                    failures.append(exc)
                    return

        def ready(i):
            customer = group["customers"][i%10]
            order = call(customer,"orders",dict(restaurant_id=shop["id"],total=10,dropoff=near),uuid4().hex)
            oid = order["id"]
            event = dict(id=uuid4().hex,type="payment.succeeded",data=dict(order_id=oid,amount=10))
            client.post("payments/webhook",**signed(event)).raise_for_status()
            for status in ("ACCEPTED","READY"):
                call(shop,f"orders/{oid}/status",dict(status=status))
            return oid

        def take(rider):
            path = f"riders/{rider['id']}/offers"
            result = []
            for offer in call(rider,path)["offers"]:
                order = call(rider,path+"/"+offer["offer_id"]+"/accept",{})
                assert order["id"]==offer["order_id"] and order["rider_id"]==rider["id"]
                result.append((order["id"],rider))
            return result

        def deliver(pair):
            oid,rider = pair
            for status in ("PICKED_UP","DELIVERED"):
                order = call(rider,f"orders/{oid}/status",dict(status=status))
                assert order["status"]==status and order["rider_id"]==rider["id"]

        move(0)
        thread = threading.Thread(target=moving)
        thread.start()
        try:
            pending = set(pool.map(ready,range(count)))
            assert len(pending)==count
            peak = 0
            while pending:
                if time.monotonic()-start>120:
                    raise TimeoutError(f"{len(pending)} unassigned")
                taken = [x for batch in pool.map(take,riders) for x in batch]
                loads = Counter(r["id"] for _,r in taken)
                peak = max([peak,*loads.values()])
                assert peak<=2
                for oid,_ in taken:
                    pending.remove(oid)
                list(pool.map(deliver,taken))
                if not taken:
                    time.sleep(0.3)
            if failures:
                raise failures[0]
            elapsed = time.monotonic()-start
            print(f"delivered={count} riders=100 peak_active={peak} seconds={elapsed:.2f}",flush=True)
            assert elapsed<=120
        finally:
            stop.set()
            thread.join()


if __name__=="__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--url",default="http://127.0.0.1:8000")
    p.add_argument("--orders",type=int,default=200)
    args = p.parse_args()
    simulate(args.url,args.orders)
