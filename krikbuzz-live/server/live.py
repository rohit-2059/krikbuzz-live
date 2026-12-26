import asyncio
from dataclasses import dataclass, field

from starlette.websockets import WebSocketDisconnect

from .store import pack


@dataclass(eq=False)
class Peer:
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=96))
    overflow: asyncio.Event = field(default_factory=asyncio.Event)
    replaying: bool = True


class Hub:
    def __init__(self, store):
        self.store = store
        self.rooms = {}

    def publish(self, match_id, event):
        room = self.rooms.get(match_id)
        if not room:
            return
        message = pack(event)
        seq = event["seq"] if event["type"] == "ball" else None
        for peer in room:
            if peer.replaying or peer.overflow.is_set():
                continue
            try:
                peer.queue.put_nowait((seq, message))
            except asyncio.QueueFull:
                peer.overflow.set()

    async def stream(self, socket, match_id, cursor):
        await socket.accept()
        peer = Peer()
        room = self.rooms.setdefault(match_id, set())
        room.add(peer)
        tasks = {
            asyncio.create_task(self.send(socket, match_id, cursor, peer)),
            asyncio.create_task(self.wait_for_disconnect(socket)),
            asyncio.create_task(peer.overflow.wait()),
        }
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
            if peer.overflow.is_set():
                await socket.close(1013, "Slow connection. Reconnect to catch up.")
        except (WebSocketDisconnect, asyncio.TimeoutError, OSError):
            pass
        finally:
            room.remove(peer)
            if not room:
                del self.rooms[match_id]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    async def wait_for_disconnect(socket):
        while (await socket.receive())["type"] != "websocket.disconnect":
            pass

    @staticmethod
    async def send_text(socket, message):
        await asyncio.wait_for(socket.send_text(message), timeout=10)

    async def replay(self, socket, match_id, cursor, before=None):
        while True:
            balls = self.store.balls_after(match_id, cursor, limit=128)
            if not balls:
                return cursor
            for ball in balls:
                if before is not None and ball["seq"] >= before:
                    return cursor
                await self.send_text(socket, pack(ball))
                cursor = ball["seq"]
            await asyncio.sleep(0)

    async def send(self, socket, match_id, cursor, peer):
        cursor = await self.replay(socket, match_id, cursor)
        # replay() returns directly after its final read. No delivery can interleave
        # that read and the hand-off to the queue on this event loop.
        peer.replaying = False
        await self.send_text(socket, pack({"type": "ready", "seq": cursor}))
        while True:
            seq, message = await peer.queue.get()
            if seq is not None:
                if seq <= cursor:
                    continue
                if seq > cursor + 1:
                    cursor = await self.replay(socket, match_id, cursor, before=seq)
                cursor = seq
            await self.send_text(socket, message)
