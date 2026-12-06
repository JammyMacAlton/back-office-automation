"""Version and deploy manifest helpers for PrivateCompany2 Combined Conversion 8.10."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_VERSION = "8.10.10"
VERSION_FILENAME = "VERSION.txt"
BUILD_STAMP_FILENAME = "BUILD_STAMP.txt"


def _module_dir() -> Path:
    return Path(__file__).resolve().parent


def _exe_dir() -> Path | None:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return None


def _version_candidates() -> list[Path]:
    candidates: list[Path] = []
    exe_dir = _exe_dir()
    if exe_dir is not None:
        candidates.append(exe_dir / VERSION_FILENAME)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / VERSION_FILENAME)
    candidates.append(_module_dir() / VERSION_FILENAME)
    return candidates


def _manifest_candidates() -> list[Path]:
    candidates: list[Path] = []
    exe_dir = _exe_dir()
    if exe_dir is not None:
        for name in (VERSION_FILENAME, BUILD_STAMP_FILENAME):
            candidates.append(exe_dir / name)
    for name in (VERSION_FILENAME, BUILD_STAMP_FILENAME):
        candidates.append(_module_dir() / name)
    return candidates


def parse_manifest(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip()
    return out


def read_manifest_file(path: Path) -> dict[str, str]:
    try:
        return parse_manifest(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def get_version() -> str:
    for path in _version_candidates():
        if not path.is_file():
            continue
        data = read_manifest_file(path)
        version = data.get("version")
        if version:
            return version
    return DEFAULT_VERSION


def read_deploy_info() -> dict[str, str]:
    for path in _manifest_candidates():
        if path.is_file():
            data = read_manifest_file(path)
            if data:
                return data
    return {}


def build_deploy_manifest(
    *,
    version: str,
    built_utc: str,
    fingerprint: str,
    deploy: str,
    channel: str,
) -> str:
    return (
        f"version={version}\n"
        f"built_utc={built_utc}\n"
        f"source={fingerprint}\n"
        f"deploy={deploy}\n"
        f"channel={channel}\n"
    )


def utc_now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_gui_subtitle() -> str:
    info = read_deploy_info()
    version = info.get("version") or get_version()
    built = (info.get("built_utc") or "")[:10]
    parts = [f"v{version}"]
    if built:
        parts.append(f"built {built}")
    parts.append("Auto · Home · Mixed")
    return " · ".join(parts)


def format_gui_deploy_label() -> str:
    info = read_deploy_info()
    deploy = info.get("deploy", "").strip()
    channel = info.get("channel", "").strip()
    if deploy and channel:
        return f"Deploy: {deploy} ({channel})"
    if deploy:
        return f"Deploy: {deploy}"
    return ""
