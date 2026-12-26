import argparse
import asyncio
import json
from contextlib import AsyncExitStack
from datetime import datetime, timezone
from urllib.parse import urlencode, urlsplit

import httpx
import websockets


async def receive(connection):
    return json.loads(await asyncio.wait_for(connection.recv(), timeout=8))


async def next_ball(connection):
    while True:
        event = await receive(connection)
        if event["type"] == "ball":
            return event


def ws_url(base_url, since):
    site = urlsplit(base_url)
    scheme = "wss" if site.scheme == "https" else "ws"
    query = urlencode({"matchId": "demo", "since": since})
    return f"{scheme}://{site.netloc}/ws?{query}"


async def check_live(base_url, client_count=50, delivery_count=3):
    async with httpx.AsyncClient(base_url=base_url, timeout=8, trust_env=False) as http:
        opening = (await http.get("/api/matches/demo")).raise_for_status().json()["lastSeq"]

        async with AsyncExitStack() as stack:
            async def join():
                connection = await stack.enter_async_context(websockets.connect(
                    ws_url(base_url, opening), open_timeout=7, proxy=None,
                ))
                cursor = opening
                while True:
                    event = await receive(connection)
                    if event["type"] == "ready":
                        assert cursor == event["seq"], (cursor, event)
                        return connection
                    if event["type"] == "ball":
                        cursor += 1
                        assert event["seq"] == cursor, (cursor, event)

            group = await asyncio.gather(*(join() for _ in range(client_count)))
            cursor = (await http.get("/api/matches/demo")).raise_for_status().json()["lastSeq"]

            async def observe(connection):
                latency = []
                for expected in range(cursor + 1, cursor + delivery_count + 1):
                    event = await next_ball(connection)
                    while event["seq"] < expected:
                        event = await next_ball(connection)
                    assert event["seq"] == expected, (expected, event["seq"])
                    created = datetime.fromisoformat(event["createdAt"].replace("Z", "+00:00"))
                    latency.append((datetime.now(timezone.utc) - created).total_seconds() * 1000)
                return latency

            receipt_times = await asyncio.gather(*(observe(connection) for connection in group))
            worst = max(max(times) for times in receipt_times)
            assert worst < 1000, f"Slowest delivery took {worst:.0f}ms"

            cursor += delivery_count
            await group[0].close()
            for expected in (cursor + 1, cursor + 2):
                witness = await next_ball(group[1])
                assert witness["seq"] == expected, (expected, witness["seq"])
            replayed = []
            async with websockets.connect(ws_url(base_url, cursor), open_timeout=7, proxy=None) as reconnect:
                while True:
                    event = await receive(reconnect)
                    if event["type"] == "ready":
                        assert event["seq"] == replayed[-1]
                        break
                    if event["type"] == "ball":
                        replayed.append(event["seq"])
                expected = list(range(cursor + 1, cursor + 1 + len(replayed)))
                assert len(replayed) >= 2 and replayed == expected, replayed
                after = await next_ball(reconnect)
                assert after["seq"] == replayed[-1] + 1, after["seq"]

            response = await http.get("/api/matches/demo/balls", params={"since": cursor})
            saved = response.raise_for_status().json()["balls"]
            assert [ball["seq"] for ball in saved][:len(replayed)] == replayed
            return {
                "clients": client_count, "live_balls": delivery_count, "max_latency_ms": round(worst, 1),
                "replayed_balls": len(replayed),
            }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Verify live fan-out and replay over real WebSockets.")
    parser.add_argument("url", nargs="?", default="http://127.0.0.1:8000")
    parser.add_argument("--clients", type=int, default=50)
    parser.add_argument("--balls", type=int, default=3)
    opts = parser.parse_args()
    if opts.clients < 2 or opts.balls < 1:
        parser.error("Use at least two clients and one ball.")
    print(json.dumps(asyncio.run(check_live(opts.url, opts.clients, opts.balls))))
