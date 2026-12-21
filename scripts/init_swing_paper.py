"""Copy the reviewed templates once, generating private loopback login credentials."""

import json
import os
import secrets
from pathlib import Path


DATA = Path(__file__).resolve().parents[1] / "user_data"
BASE = "config-futures-dryrun.json"
PAPER = "config-swing4h-dryrun.json"


def initialize(destination: Path = DATA) -> None:
    paths = [destination / name for name in (BASE, PAPER)]
    if any(p.exists() for p in paths):
        raise FileExistsError("Existing paper configuration found. No files changed.")
    base, paper = (
        json.loads((DATA / name.replace(".json", ".example.json")).read_text(encoding="utf-8"))
        for name in (BASE, PAPER)
    )
    if any(config.get("dry_run") is not True for config in (base, paper)):
        raise ValueError("Both templates must be dry-run only.")
    base["api_server"].update(
        enabled=True,
        password=secrets.token_urlsafe(24),
        jwt_secret_key=secrets.token_urlsafe(48),
        ws_token=secrets.token_urlsafe(32),
    )
    paper["add_config_files"] = [BASE]
    destination.mkdir(parents=True, exist_ok=True)
    created = []
    try:
        for path, config in zip(paths, (base, paper), strict=True):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            created.append(path)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(config, stream, indent=2)
                stream.write("\n")
    except OSError:
        for path in created:
            path.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    try:
        initialize()
    except FileExistsError as exc:
        raise SystemExit(str(exc)) from None
    print(f"Created {BASE} and {PAPER}. Local API credentials are in {BASE}.")
