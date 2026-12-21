"""Serve the public chart with explicit trusted hosts and no trading endpoints."""

import argparse
import os
import re
from threading import Thread

import uvicorn
from fastapi import FastAPI
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import RedirectResponse

from freqtrade.rpc.api_server.swing_alerts import router, ui


def create_app() -> FastAPI:
    host = os.getenv("SWING_VIEWER_HOST", "127.0.0.1").strip()
    port = int(os.getenv("SWING_VIEWER_PORT", "8097"))
    allowed = os.getenv("SWING_VIEWER_ALLOWED_HOSTS", "127.0.0.1,localhost")
    hosts = [name.strip().lower() for name in allowed.split(",")]
    if not host or not 1 <= port <= 65535:
        raise ValueError("Invalid SWING_VIEWER_HOST or SWING_VIEWER_PORT")
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9.\-]*", name) for name in hosts):
        raise ValueError("SWING_VIEWER_ALLOWED_HOSTS requires explicit hostnames without ports")
    viewer = FastAPI(openapi_url=None)
    viewer.state.bind = (host, port)
    viewer.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts, www_redirect=False)
    viewer.include_router(ui)
    viewer.include_router(router, prefix="/api/v1")

    @viewer.get("/")
    def home():
        return RedirectResponse("/swing-alerts")

    return viewer


app = create_app()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    host, port = app.state.bind
    if not args.no_browser and host in {"127.0.0.1", "localhost"}:
        from main import _open_web_ui_when_ready, _port_is_open

        if _port_is_open(host, port):
            raise SystemExit(f"Port {port} already in use. Check the existing viewer.")
        Thread(target=_open_web_ui_when_ready, args=(host, port), daemon=True).start()
    uvicorn.run(app, host=host, port=port, access_log=False)


if __name__ == "__main__":
    main()
