"""启动入口：python -m app.main"""

from __future__ import annotations

import os

import uvicorn

from .api import app
from .config import CONFIG

if __name__ == "__main__":
    host = os.environ.get("HOST") or "127.0.0.1"
    raw_port = os.environ.get("PORT") or CONFIG.get("port", 8100)
    try:
        port = int(raw_port)
    except (TypeError, ValueError):
        raise SystemExit(f"Invalid PORT environment variable: {raw_port!r}")
    if not 1 <= port <= 65535:
        raise SystemExit(f"PORT out of range (1-65535): {raw_port!r}")
    uvicorn.run(app, host=host, port=port)
