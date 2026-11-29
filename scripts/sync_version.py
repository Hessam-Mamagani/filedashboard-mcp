"""Synchronize package version across pyproject.toml, Python modules, server.json, and plugin.json."""

from __future__ import annotations

import argparse
import json
import re
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG_NAME = "filedashboard-mcp"


def _parse_semver(v: str) -> tuple[int, int, int]:
    parts = [int(x) for x in v.strip().split(".")[:3]]
    while len(parts) < 3:
        parts.append(0)
    return parts[0], parts[1], parts[2]


def _get_live_pypi_version() -> str | None:
    url = f"https://pypi.org/pypi/{PKG_NAME}/json"
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return str(data["info"]["version"])
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def _read_current_version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, flags=re.MULTILINE)
    if not m:
        raise RuntimeError("Could not find version in pyproject.toml")
    return m.group(1)


def _sync_all(version: str) -> None:
    # 1. pyproject.toml
    pyproj = ROOT / "pyproject.toml"
    pyproj.write_text(
        re.sub(
            r'^(version\s*=\s*)"[^"]+"',
            rf'\1"{version}"',
            pyproj.read_text(encoding="utf-8"),
            count=1,
            flags=re.MULTILINE,
        ),
        encoding="utf-8",
    )

    # 2. src/filedashboard_mcp/__init__.py
    init_py = ROOT / "src" / "filedashboard_mcp" / "__init__.py"
    init_py.write_text(
        re.sub(
            r'__version__\s*=\s*"[^"]+"',
            f'__version__ = "{version}"',
            init_py.read_text(encoding="utf-8"),
            count=1,
        ),
        encoding="utf-8",
    )

    # 3. src/filedashboard_mcp/web.py
    web_py = ROOT / "src" / "filedashboard_mcp" / "web.py"
    web_text = web_py.read_text(encoding="utf-8")
    web_text = re.sub(r'version="[^"]+"', f'version="{version}"', web_text)
    web_text = re.sub(r'"version":\s*"[^"]+"', f'"version": "{version}"', web_text)
    web_py.write_text(web_text, encoding="utf-8")

    # 4. server.json
    srv_json = ROOT / "server.json"
    data = json.loads(srv_json.read_text(encoding="utf-8"))
    data["version"] = version
    for pkg in data.get("packages", []):
        pkg["version"] = version
    srv_json.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    # 5. plugin/plugin.json
    plg_json = ROOT / "plugin" / "plugin.json"
    pdata = json.loads(plg_json.read_text(encoding="utf-8"))
    pdata["version"] = version
    plg_json.write_text(json.dumps(pdata, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", help="Explicit version X.Y.Z to write")
    parser.add_argument("--auto-from-pypi", action="store_true", help="Bump patch if <= live PyPI version")
    args = parser.parse_args()

    current = _read_current_version()
    target = args.version or current

    if args.auto_from_pypi and not args.version:
        live = _get_live_pypi_version()
        if live and _parse_semver(current) <= _parse_semver(live):
            maj, min_, pat = _parse_semver(live)
            target = f"{maj}.{min_}.{pat + 1}"

    _sync_all(target)
    print(target)


if __name__ == "__main__":
    main()
