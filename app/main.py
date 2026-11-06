"""启动入口：python -m app.main"""

from __future__ import annotations

import uvicorn

from .api import app
from .config import CONFIG

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(CONFIG.get("port", 8100)))
