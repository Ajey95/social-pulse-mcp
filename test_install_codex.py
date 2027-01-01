import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
INSTALLER = ROOT / "install_codex.py"
NAME = "social-pulse-mcp"


def invoke(profile, cwd, *args):
    return subprocess.run(
        [sys.executable, str(INSTALLER), *args],
        cwd=cwd,
        env={**os.environ, "CODEX_HOME": str(profile)},
        capture_output=True,
        check=False,
        text=True,
        encoding="utf-8",
    )


def test_print_portable_client_settings(tmp_path):
    profile = tmp_path / "unused codex profile"
    process = invoke(profile, tmp_path, "--print-mcp-json")
    assert process.returncode == 0, process.stderr
    settings = json.loads(process.stdout)["mcpServers"][NAME]
    assert Path(settings["command"]).samefile(sys.executable)
    assert Path(settings["args"][0]).samefile(ROOT / "server.py")
    assert not profile.exists()


def test_install_from_independent_directory_preserves_settings(tmp_path):
    profile = tmp_path / "alternate codex profile"
    profile.mkdir()
    config = profile / "config.toml"
    existing = b"# preserve this comment\n[features]\nsample_setting = true\n"
    config.write_bytes(existing)
    process = invoke(profile, tmp_path)
    assert process.returncode == 0, process.stderr
    installed = config.read_bytes()
    assert installed.startswith(existing)
    registered = tomllib.loads(installed.decode())["mcp_servers"][NAME]
    assert Path(registered["command"]).samefile(sys.executable)
    assert Path(registered["args"][0]).samefile(ROOT / "server.py")
    assert (profile / "skills" / NAME / "SKILL.md").read_bytes() == (
        ROOT / "skill" / NAME / "SKILL.md"
    ).read_bytes()
    assert invoke(profile, tmp_path).returncode == 0
    assert config.read_bytes() == installed


def test_conflicting_existing_registration_is_preserved(tmp_path):
    config = tmp_path / "config.toml"
    existing = b'[mcp_servers.social-pulse-mcp]\ncommand = "different-installation"\n'
    config.write_bytes(existing)
    process = invoke(tmp_path, tmp_path)
    assert process.returncode != 0 and "different" in process.stderr
    assert config.read_bytes() == existing
    assert not (tmp_path / "skills").exists()
