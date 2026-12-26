import os
from pathlib import Path

import uvicorn


if __name__ == "__main__":
    config = Path(".env")
    if config.is_file():
        for line in config.read_text(encoding="utf-8-sig").splitlines():
            key, separator, value = line.strip().partition("=")
            key, value = key.strip(), value.strip()
            if separator and key.isidentifier():
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                os.environ.setdefault(key, value)
    uvicorn.run(
        "server.app:app",
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "8000")),
        ws_max_size=2**16,
        ws_ping_interval=20,
        ws_ping_timeout=15,
        access_log=os.getenv("ACCESS_LOG", "0") == "1",
    )
