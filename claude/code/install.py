# SPDX-FileCopyrightText: 2026 Stefan Palan, Jürgen Fleiß
# SPDX-License-Identifier: GPL-3.0-or-later
"""Claude Code inside a Flatpak, where the user's own `claude` is not visible and ~/.local is read-only: the plugin
downloads Anthropic's native build into the app's own data folder, checks it against the sha256 of Anthropic's
manifest, and keeps it up to date (Claude Code's own updater writes to ~/.local, so it is switched off there).

    $XDG_DATA_HOME/claude-code/<version>/claude     one folder per installed version
    $XDG_DATA_HOME/claude-code/bin/claude           a link to the current one; `find_claude` looks here
    $XDG_DATA_HOME/claude-code/last-check           its mtime is the last look for a newer version

Nothing is downloaded until the user asks (the view's button calls `install_claude`); only then does `update_claude`
look for newer versions. Blocking network and disk work: not for the GUI thread. Nothing here does anything outside
a Flatpak. No Qt.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import tempfile
import time
import urllib.request
from pathlib import Path

RELEASES_URL = "https://downloads.claude.ai/claude-code-releases"
PLATFORMS = {"x86_64": "linux-x64", "amd64": "linux-x64", "aarch64": "linux-arm64", "arm64": "linux-arm64"}
VERSION = re.compile(r"\d+\.\d+\.\d+")
SHA256 = re.compile(r"[0-9a-f]{64}")
TIMEOUT_S = 30
CHUNK = 1 << 20
UPDATE_INTERVAL_S = 24 * 3600
AUTO_UPDATE_SETTING = "auto_update_claude_code"        # the plugin's setting, on by default; the settings page switches it
DOWNLOAD_BUTTON = "Download Claude Code from Anthropic (about 400 MB)"
DOWNLOAD_NOTICE = ("SlideMage runs in a sandbox here and cannot see a Claude Code of your own. It can download Claude Code from "
                   "Anthropic (downloads.claude.ai, about 400 MB) into its own data folder, check its checksum and keep it "
                   "up to date (switch that off in the settings). Nothing is downloaded until you click.")
DOWNLOADING = "Claude Code is being downloaded from Anthropic (about 400 MB). This can take a few minutes."


class InstallError(OSError):
    """Claude Code could not be installed; the message is meant for the user."""


def in_flatpak() -> bool:
    return bool(os.environ.get("FLATPAK_ID")) or Path("/.flatpak-info").exists()


def install_root() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "claude-code"


def bin_dir() -> Path:
    return install_root() / "bin"


def _checked() -> None:
    install_root().mkdir(parents=True, exist_ok=True)
    (install_root() / "last-check").touch()


def _get(url: str):
    return urllib.request.urlopen(url, timeout=TIMEOUT_S)


def _fetch_text(url: str) -> str:
    with _get(url) as response:
        return response.read().decode("utf-8").strip()


def _latest_version() -> str:
    version = _fetch_text(f"{RELEASES_URL}/latest")
    if not VERSION.fullmatch(version):
        raise InstallError(f"Anthropic's release server named no version ({version[:40]!r}).")
    return version


def _download(url: str, expected: str, destination: Path) -> None:
    """Write `url` to a temporary file next to `destination`, and move it there only when its sha256 is `expected`."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".claude.", suffix=".part", dir=destination.parent)
    temporary = Path(name)
    try:
        digest = hashlib.sha256()
        with os.fdopen(fd, "wb") as out, _get(url) as response:
            while chunk := response.read(CHUNK):
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != expected:
            raise InstallError("The download of Claude Code does not match the checksum Anthropic published, so it was discarded.")
        temporary.chmod(0o755)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def _link(version: str) -> None:
    """Point bin/claude at the version's binary, replacing the old link in one step."""
    bin_dir().mkdir(parents=True, exist_ok=True)
    temporary = bin_dir() / ".claude.new"
    temporary.unlink(missing_ok=True)
    temporary.symlink_to(Path("..") / version / "claude")
    os.replace(temporary, bin_dir() / "claude")


def _install(version: str) -> Path:
    system = PLATFORMS.get(platform.machine().lower())
    if system is None:
        raise InstallError(f"Anthropic has no Claude Code build for this processor ({platform.machine()}).")
    binary = install_root() / version / "claude"
    if not binary.is_file():
        manifest = json.loads(_fetch_text(f"{RELEASES_URL}/{version}/manifest.json"))
        checksum = manifest.get("platforms", {}).get(system, {}).get("checksum", "")
        if not SHA256.fullmatch(checksum):
            raise InstallError(f"Anthropic's manifest for Claude Code {version} has no checksum for {system}.")
        _download(f"{RELEASES_URL}/{version}/{system}/claude", checksum, binary)
    _link(version)
    for old in install_root().iterdir():
        if old.is_dir() and old.name not in (version, bin_dir().name):
            shutil.rmtree(old, ignore_errors=True)
    _checked()
    return bin_dir() / "claude"


def install_claude() -> Path:
    """Download the newest Claude Code from Anthropic, verify it and make it the current one; the path of
    `claude`. Raises InstallError, with a message for the user, when that fails: the previous version stays."""
    try:
        return _install(_latest_version())
    except InstallError:
        raise
    except (OSError, ValueError) as error:       # offline, refused, disk full; an answer that is not JSON
        raise InstallError(f"Claude Code could not be downloaded from Anthropic ({error}). Check the internet connection and try again.") from error


def update_claude() -> None:
    """Install a newer Claude Code than the current one, looking at most once a day; a failure changes nothing, and
    the next day tries again. Does nothing outside a Flatpak, or before the user's own first download (its marker)."""
    marker = install_root() / "last-check"
    if not in_flatpak() or not marker.exists() or time.time() - marker.stat().st_mtime < UPDATE_INTERVAL_S:
        return
    try:
        install_claude()
    except InstallError:
        _checked()
