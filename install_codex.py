"""Register only this stdio service and its skill, without replacing unrelated settings."""

import argparse
import json
import os
import shutil
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "social-pulse-mcp"
CODEX_DIR = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
SETTINGS = {
    "command": sys.executable,
    "args": [str(ROOT / "server.py")],
    "startup_timeout_sec": 30,
    "tool_timeout_sec": 1200,
}


def install():
    config = CODEX_DIR / "config.toml"
    src = ROOT / "skill" / NAME
    dest = CODEX_DIR / "skills" / NAME
    original = config.read_bytes() if config.exists() else b""
    parsed = tomllib.loads(original.decode("utf-8-sig"))
    existing = parsed.get("mcp_servers", {}).get(NAME)
    if existing is not None and existing != SETTINGS:
        raise SystemExit(
            "A different social-pulse-mcp entry exists. Check config.toml before updating."
        )
    if dest.exists() and any(
        not (dest / f.relative_to(src)).is_file()
        or (dest / f.relative_to(src)).read_bytes() != f.read_bytes()
        for f in src.rglob("*")
        if f.is_file()
    ):
        raise SystemExit(
            "A different copy of the skill already exists. Preserve and review it first."
        )
    if existing is None:
        block = f"\n[mcp_servers.{NAME}]\n" + "".join(
            f"{k} = {json.dumps(v, ensure_ascii=False)}\n" for k, v in SETTINGS.items()
        )
        proposed = original + block.encode()
        parsed.setdefault("mcp_servers", {})[NAME] = SETTINGS
        if tomllib.loads(proposed.decode("utf-8-sig")) != parsed:
            raise SystemExit("Could not verify the configuration change.")
        CODEX_DIR.mkdir(parents=True, exist_ok=True)
        with config.open("a+b") as out:
            out.seek(0)
            if out.read() != original:
                raise SystemExit("Configuration changed during installation. Retry.")
            out.write(block.encode())
    if not dest.exists():
        shutil.copytree(src, dest)
    print("Registered", NAME, "in", config, "and", dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--print-mcp-json",
        action="store_true",
        help="Print an absolute-path mcpServers JSON entry without modifying client settings.",
    )
    if parser.parse_args().print_mcp_json:
        launch = {key: SETTINGS[key] for key in ("command", "args")}
        print(json.dumps({"mcpServers": {NAME: launch}}, indent=2))
    else:
        install()
