#!/usr/bin/env python3
"""Karaoke queue worker (the karaoke-worker compose service).

The API server queues a song by writing <root>/<uuid>/request.json. This loop takes
requests one at a time, oldest first, runs karaoke.py for each, and keeps
<root>/<uuid>/status.json up to date:

  {"state": "processing" | "failed", "error": "...", "updated_at": "..."}

Done = karaoke.json exists (request.json and status.json are removed). A request left
behind by a crash is simply picked up again on restart.
"""

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

ROOT = os.environ.get("KARAOKE_ROOT", "/karaoke")
API = os.environ.get("KARAOKE_API", "http://server:8477")
POLL_SECONDS = 5
TIMEOUT_SECONDS = 30 * 60
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def log(msg: str) -> None:
    print(f"[karaoke-worker] {msg}", flush=True)


def write_status(song_dir: str, state: str, error: str | None = None) -> None:
    doc = {"state": state, "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if error:
        doc["error"] = error
    tmp = os.path.join(song_dir, ".status.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f)
    os.replace(tmp, os.path.join(song_dir, "status.json"))


def remove(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def next_request() -> tuple[str, str] | None:
    """(uuid, song_dir) of the oldest pending request, or None."""
    pending = []
    try:
        names = os.listdir(ROOT)
    except FileNotFoundError:
        return None
    for name in names:
        if not UUID_RE.match(name):
            continue
        song_dir = os.path.join(ROOT, name)
        req = os.path.join(song_dir, "request.json")
        if not os.path.exists(req):
            continue
        if os.path.exists(os.path.join(song_dir, "karaoke.json")):
            remove(req)  # already done
            continue
        pending.append((os.path.getmtime(req), name, song_dir))
    if not pending:
        return None
    _, name, song_dir = min(pending)
    return name, song_dir


def process(uuid: str, song_dir: str) -> None:
    log(f"{uuid}: start")
    write_status(song_dir, "processing")
    t0 = time.time()
    try:
        run = subprocess.run(
            [sys.executable, "/app/karaoke.py", "--song", uuid, "--api", API, "--out", song_dir],
            capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
        )
        ok = run.returncode == 0 and os.path.exists(os.path.join(song_dir, "karaoke.json"))
        err = "" if ok else (run.stderr or run.stdout or f"exit {run.returncode}").strip()
    except subprocess.TimeoutExpired:
        ok, err = False, f"timed out after {TIMEOUT_SECONDS // 60} min"

    remove(os.path.join(song_dir, "request.json"))
    if ok:
        remove(os.path.join(song_dir, "status.json"))
        log(f"{uuid}: ready in {time.time() - t0:.0f}s")
    else:
        # Last meaningful line only: enough to see what failed, nothing internal.
        last = [l for l in err.splitlines() if l.strip()][-1:] or ["unknown error"]
        write_status(song_dir, "failed", last[0][-300:])
        log(f"{uuid}: failed: {err[-2000:]}")


def main() -> None:
    log(f"watching {ROOT}, api {API}")
    while True:
        item = next_request()
        if item:
            process(*item)
        else:
            time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
