"""Run the API locally on any OS:  python -m app.serve [--port 8000]

Why not plain `uvicorn app.main:app`? On Windows, uvicorn uses the proactor
event loop, which psycopg's async driver does not support. This runner
starts uvicorn on a selector loop instead. Linux (Railway) is unaffected
and the Docker image still runs uvicorn directly.
"""

from __future__ import annotations

import asyncio
import sys

import uvicorn


def main() -> None:
    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8000
    server = uvicorn.Server(uvicorn.Config("app.main:app", host="127.0.0.1", port=port, loop="none"))
    asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop)


if __name__ == "__main__":
    main()
