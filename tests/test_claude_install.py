# SPDX-FileCopyrightText: 2026 Stefan Palan, Jürgen Fleiß
# SPDX-License-Identifier: GPL-3.0-or-later
"""Claude Code inside a Flatpak (code/install.py): the download from Anthropic's release server with its checksum, the
daily look for a newer version, and that nothing changes outside a Flatpak. No network: the server is a dict of bytes."""
from __future__ import annotations

import hashlib
import io
import json
import os
import time
import urllib.error

import pytest

from claude.code import install, launch

URL = install.RELEASES_URL


class Server:
    """Stands in for downloads.claude.ai: `files` maps a path below the releases folder to its bytes."""

    def __init__(self, version="2.1.7", payload=b"#!/bin/sh\necho claude\n", checksum=None):
        checksum = checksum or hashlib.sha256(payload).hexdigest()
        self.files = {"latest": version.encode(),
                      f"{version}/manifest.json": json.dumps({"platforms": {"linux-x64": {"checksum": checksum}}}).encode(),
                      f"{version}/linux-x64/claude": payload}
        self.requests = []
        self.offline = False

    def __call__(self, url, timeout=None):
        self.requests.append(url)
        if self.offline:
            raise urllib.error.URLError("no route to host")
        return io.BytesIO(self.files[url.removeprefix(URL + "/")])

    def release(self, version, payload):
        self.files.update(Server(version, payload).files)


@pytest.fixture
def flatpak(tmp_path, monkeypatch):
    monkeypatch.setenv("FLATPAK_ID", "io.github.SlideMage.SlideMage")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(launch.Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(install.platform, "machine", lambda: "x86_64")
    server = Server()
    monkeypatch.setattr(install, "_get", server)
    return server


def test_install_downloads_verifies_and_links_the_binary(flatpak):
    claude = install.install_claude()
    assert claude == install.bin_dir() / "claude" and claude.is_symlink()
    assert claude.resolve() == install.install_root() / "2.1.7" / "claude"
    assert claude.read_text() == "#!/bin/sh\necho claude\n" and os.access(claude, os.X_OK)
    assert launch.find_claude() == claude
    assert [url.removeprefix(URL + "/") for url in flatpak.requests] == ["latest", "2.1.7/manifest.json", "2.1.7/linux-x64/claude"]


def test_a_newer_version_replaces_the_link_and_removes_the_old_version(flatpak):
    install.install_claude()
    flatpak.release("2.1.8", b"#!/bin/sh\necho newer\n")
    flatpak.files["latest"] = b"2.1.8"
    claude = install.install_claude()
    assert claude.resolve() == install.install_root() / "2.1.8" / "claude"
    assert sorted(p.name for p in install.install_root().iterdir() if p.is_dir()) == ["2.1.8", "bin"]


def test_a_checksum_mismatch_installs_nothing_and_keeps_the_old_version(flatpak):
    install.install_claude()
    flatpak.release("2.1.8", b"tampered")
    flatpak.files["2.1.8/manifest.json"] = json.dumps({"platforms": {"linux-x64": {"checksum": "0" * 64}}}).encode()
    flatpak.files["latest"] = b"2.1.8"
    with pytest.raises(install.InstallError, match="checksum"):
        install.install_claude()
    assert (install.bin_dir() / "claude").resolve() == install.install_root() / "2.1.7" / "claude"
    assert not (install.install_root() / "2.1.8" / "claude").exists()
    assert not list(install.install_root().rglob("*.part"))


def test_offline_says_so_and_leaves_nothing_behind(flatpak):
    flatpak.offline = True
    with pytest.raises(install.InstallError, match="internet connection"):
        install.install_claude()
    assert launch.find_claude() is None and not list(install.install_root().rglob("claude"))


def test_a_manifest_without_the_platform_or_an_unknown_processor_is_refused(flatpak, monkeypatch):
    flatpak.files["2.1.7/manifest.json"] = b'{"platforms": {}}'
    with pytest.raises(install.InstallError, match="no checksum"):
        install.install_claude()
    monkeypatch.setattr(install.platform, "machine", lambda: "riscv64")
    with pytest.raises(install.InstallError, match="no Claude Code build"):
        install.install_claude()


def test_nothing_is_updated_before_the_user_has_downloaded_claude_code(flatpak):
    install.update_claude()
    assert flatpak.requests == [] and not install.install_root().exists()


def test_the_update_check_runs_once_a_day(flatpak):
    install.install_claude()
    flatpak.requests.clear()
    install.update_claude()
    assert flatpak.requests == []                                   # the install just looked
    marker = install.install_root() / "last-check"
    old = time.time() - install.UPDATE_INTERVAL_S - 60
    os.utime(marker, (old, old))
    flatpak.offline = True
    install.update_claude()                                         # offline: no error, and tomorrow it tries again
    assert len(flatpak.requests) == 1 and time.time() - marker.stat().st_mtime < 60
    install.update_claude()
    assert len(flatpak.requests) == 1
    os.utime(marker, (old, old))
    flatpak.offline = False
    flatpak.release("2.1.8", b"#!/bin/sh\necho newer\n")
    flatpak.files["latest"] = b"2.1.8"
    install.update_claude()
    assert (install.bin_dir() / "claude").resolve().parent.name == "2.1.8"


def test_outside_a_flatpak_nothing_is_installed_found_or_changed(tmp_path, monkeypatch):
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    monkeypatch.setattr(install, "in_flatpak", lambda: False)
    monkeypatch.setattr(launch, "in_flatpak", lambda: False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(launch.Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(install, "_get", lambda *a, **k: pytest.fail("no request outside a Flatpak"))
    install.update_claude()
    bin_claude = install.bin_dir() / "claude"
    bin_claude.parent.mkdir(parents=True)
    bin_claude.write_text("#!/bin/sh\n")
    bin_claude.chmod(0o755)
    assert launch.find_claude() is None
    assert "DISABLE_AUTOUPDATER" not in launch.clean_environment(bin_claude, {})
    assert not (install.install_root() / "last-check").exists()


def test_in_a_flatpak_claude_codes_own_updater_is_off_unless_the_user_chose(flatpak, tmp_path):
    claude = tmp_path / "claude"
    assert launch.clean_environment(claude, {})["DISABLE_AUTOUPDATER"] == "1"
    assert launch.clean_environment(claude, {"DISABLE_AUTOUPDATER": "0"})["DISABLE_AUTOUPDATER"] == "0"
