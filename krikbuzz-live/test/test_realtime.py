import asyncio
import socket
import unittest

import uvicorn

from server.app import Settings, create_app
from test.load_live import check_live


class RealtimeNetwork(unittest.IsolatedAsyncioTestCase):
    async def test_fifty_real_clients_receive_every_ball_and_reconnect(self):
        asyncio.get_running_loop().set_debug(False)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            server = uvicorn.Server(uvicorn.Config(
                create_app(Settings(db_path=":memory:", interval=0.5)),
                log_level="error",
                ws="websockets",
                lifespan="on",
            ))
            port = listener.getsockname()[1]
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                for _ in range(100):
                    if server.started:
                        break
                    await asyncio.sleep(0.02)
                self.assertTrue(server.started)
                results = await check_live(f"http://127.0.0.1:{port}", 50, 4)
                self.assertLess(results["max_latency_ms"], 1000)
                print(f"50-client measurement: {results}")
            finally:
                server.should_exit = True
                await serving
