"""启动入口：python -m app.main"""

from __future__ import annotations

import os

import uvicorn

from .api import app
from .config import CONFIG

if __name__ == "__main__":
    host = os.environ.get("HOST") or "127.0.0.1"
    port = int(os.environ.get("PORT") or CONFIG.get("port", 8100))
    uvicorn.run(app, host=host, port=port)
