"""Offline V7.3 path and integrity check. Does not import or run collector code."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

PINS = dict(
    float="dc8695bf973dae294675c6514a092f690b2ff2679b37cd159bc103614324d19b",
    news="32a3cdb9a10e631a53e069a4a449e9fa2dda8cbf383c81d0aaf44c66182d3e1e",
)


def inspect_project(root):
    if not root or not Path(root).is_absolute():
        return dict(status="ABSOLUTE_ROOT_REQUIRED", execution_allowed=False)
    root = Path(root)
    checks = {"interpreter": "FOUND" if (root / ".venv/Scripts/python.exe").is_file() else "MISSING"}
    for lane, pin in PINS.items():
        path = root / "src/strategies/ross_momentum" / f"observer_{lane}_bridge.py"
        try:
            checks[lane] = (
                "MATCH"
                if sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() == pin
                else "MISMATCH"
            )
        except OSError:
            checks[lane] = "UNREADABLE"
    ok = all(value in ("FOUND", "MATCH") for value in checks.values())
    return dict(status="FILES_MATCH" if ok else "UNAVAILABLE", checks=checks, execution_allowed=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root")
    result = inspect_project(parser.parse_args().root)
    print(json.dumps(result))
    raise SystemExit(0 if result["status"] == "FILES_MATCH" else 1)
