"""Open just the public 4h chart on loopback. No Freqtrade worker or account APIs."""

from threading import Thread

import uvicorn
from fastapi import FastAPI
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import RedirectResponse

from freqtrade.rpc.api_server.swing_alerts import router, ui


app = FastAPI(openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
app.include_router(ui)
app.include_router(router, prefix="/api/v1")


@app.get("/")
def home():
    return RedirectResponse("/swing-alerts")


if __name__ == "__main__":
    from main import _open_web_ui_when_ready, _port_is_open

    host, port = "127.0.0.1", 8097
    if _port_is_open(host, port):
        raise SystemExit(f"Port {port} already in use. Check the existing viewer.")
    Thread(target=_open_web_ui_when_ready, args=(host, port), daemon=True).start()
    uvicorn.run(app, host=host, port=port, access_log=False)
