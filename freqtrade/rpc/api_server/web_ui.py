from pathlib import Path

from fastapi import APIRouter
from fastapi.exceptions import HTTPException
from starlette.responses import FileResponse, HTMLResponse

from freqtrade.rpc.api_server.swing_alerts import ui as swing_alerts_ui


router_ui = APIRouter(include_in_schema=False, tags=["Web UI"])
router_ui.include_router(swing_alerts_ui)
RULE_UI = Path(__file__).parent / "ui/rule-backtest"


@router_ui.get("/rule-backtest")
async def rule_backtest_page():
    return FileResponse(RULE_UI / "index.html")


@router_ui.get("/rule-backtest/{asset}")
async def rule_backtest_asset(asset: str):
    assets = {
        "app.js": "text/javascript",
        "report.js": "text/javascript",
        "report-math.js": "text/javascript",
        "style.css": "text/css",
        "lightweight-charts-5.2.0.mjs": "text/javascript",
        "lightweight-charts-LICENSE.txt": "text/plain",
        "lightweight-charts-NOTICE.txt": "text/plain",
    }
    if asset not in assets:
        raise HTTPException(status_code=404, detail="Not Found")
    return FileResponse(RULE_UI / asset, media_type=assets[asset])


@router_ui.get("/favicon.ico")
async def favicon():
    return FileResponse(str(Path(__file__).parent / "ui/favicon.ico"))


@router_ui.get("/fallback_file.html")
async def fallback():
    return FileResponse(str(Path(__file__).parent / "ui/fallback_file.html"))


@router_ui.get("/ui_version")
async def ui_version():
    from freqtrade.commands.deploy_ui import read_ui_version

    uibase = Path(__file__).parent / "ui/installed/"
    version = read_ui_version(uibase)

    return {
        "version": version if version else "not_installed",
    }


@router_ui.get("/{rest_of_path:path}")
async def index_html(rest_of_path: str):
    """
    Emulate path fallback to index.html.
    """
    if rest_of_path.startswith(("api", ".")):
        raise HTTPException(status_code=404, detail="Not Found")
    uibase = (Path(__file__).parent / "ui/installed/").resolve()
    filename = (uibase / rest_of_path).resolve()
    # It's security relevant to check "relative_to".
    # Without this, Directory-traversal is possible.
    media_type: str | None = None
    if filename.suffix == ".js":
        # Force text/javascript for .js files - Circumvent faulty system configuration
        media_type = "application/javascript"
    if filename.is_file() and filename.is_relative_to(uibase):
        return FileResponse(str(filename), media_type=media_type)

    index_file = uibase / "index.html"
    if not index_file.is_file():
        return FileResponse(str(uibase.parent / "fallback_file.html"))
    # Fall back to index.html, as indicated by vue router docs
    html = index_file.read_text(encoding="utf-8")
    link = (
        '<link rel="stylesheet" href="/swing-alerts/frequi.css">'
        '<nav id="ft-tools" aria-label="行情和回测">'
        '<a href="/swing-alerts" id="ft-swings" aria-haspopup="dialog" aria-expanded="false">'
        '多周期顶底预警<span id="ft-swing-state" role="status"></span></a>'
        '<a href="/rule-backtest">通用回测</a></nav>'
        '<dialog id="ft-swing-panel" aria-label="多周期顶底预警"></dialog>'
        '<script type="module" src="/swing-alerts/frequi.js"></script>'
    )
    return HTMLResponse(html.replace("</body>", f"{link}\n</body>", 1))
