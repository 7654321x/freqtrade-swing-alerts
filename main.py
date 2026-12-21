"""Start a Freqtrade bot and open its local web UI."""

import argparse
import json
import os
import socket
import time
import webbrowser
from pathlib import Path
from threading import Thread

from freqtrade.main import main as freqtrade_main


PROJECT_ROOT = Path(__file__).resolve().parent
CONFIG_PATH = PROJECT_ROOT / "user_data" / "config-futures-dryrun.json"
WEB_UI_STARTUP_TIMEOUT = 60


def _parse_args() -> tuple[Path, list[str]]:
    parser = argparse.ArgumentParser(description="Start a Freqtrade bot.")
    parser.add_argument(
        "--config",
        type=Path,
        default=CONFIG_PATH,
        help="Bot configuration file. Defaults to the futures dry-run config.",
    )
    args, freqtrade_args = parser.parse_known_args()

    config_path = args.config.expanduser()
    if not config_path.is_absolute():
        config_path = PROJECT_ROOT / config_path
    return config_path.resolve(), freqtrade_args


def _web_ui_details(config_path: Path) -> tuple[str, int] | None:
    with config_path.open(encoding="utf-8") as config_file:
        config = json.load(config_file)

    api_server = config.get("api_server", {})
    if not api_server.get("enabled", False):
        return None

    listen_ip = str(api_server.get("listen_ip_address", "127.0.0.1"))
    browser_host = "127.0.0.1" if listen_ip in {"0.0.0.0", "::"} else listen_ip
    port = int(api_server.get("listen_port", 8080))
    return browser_host, port


def _port_is_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.25):
            return True
    except OSError:
        return False


def _open_web_ui_when_ready(host: str, port: int) -> None:
    deadline = time.monotonic() + WEB_UI_STARTUP_TIMEOUT
    while time.monotonic() < deadline:
        if _port_is_open(host, port):
            url_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
            url = f"http://{url_host}:{port}"
            if not webbrowser.open(url, new=2):
                print(f"Could not open a browser automatically. Open {url} manually.")
            return
        time.sleep(0.25)

    print(f"Web UI did not start within {WEB_UI_STARTUP_TIMEOUT} seconds.")


def run(config_path: Path = CONFIG_PATH, freqtrade_args: list[str] | None = None) -> None:
    os.chdir(PROJECT_ROOT)
    config_path = config_path.resolve()
    web_ui = _web_ui_details(config_path)

    if web_ui:
        host, port = web_ui
        if _port_is_open(host, port):
            raise RuntimeError(
                f"Web UI port {port} is already in use. "
                "Assign a different api_server.listen_port to each bot."
            )
        Thread(
            target=_open_web_ui_when_ready,
            args=(host, port),
            daemon=True,
        ).start()

    freqtrade_main(
        ["trade", "--config", str(config_path), *(freqtrade_args or [])]
    )


if __name__ == "__main__":
    selected_config, extra_args = _parse_args()
    run(selected_config, extra_args)
