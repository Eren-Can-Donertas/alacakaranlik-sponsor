"""Kurulum/güncelleme betikleri: doğrulama ve kesintide eski sürümün korunması. Gerçek indirme yapılmaz; betikler
yerel bir sahte sürüm klasörüyle (ALACAKARANLIK_SOURCE) ve sahte ev klasöründe çalışır. kur.sh macOS/Linux'ta,
kur.ps1 yalnız Windows'ta sınanır; diğer platformda bu testler gerekçesiyle ATLANIR (başarılı sayılmaz)."""
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from conftest import ROOT

APP = "AlacakaranlikSponsor"
IS_WIN, IS_MAC = sys.platform == "win32", sys.platform == "darwin"
posix_only = pytest.mark.skipif(IS_WIN or not shutil.which("bash"), reason="kur.sh yalnız macOS/Linux'ta sınanır")
windows_only = pytest.mark.skipif(not IS_WIN, reason="kur.ps1 yalnız Windows'ta sınanır")


def _asset_name():
    return f"{APP}-windows.zip" if IS_WIN else f"{APP}-macos.zip" if IS_MAC else f"{APP}-linux.tar.gz"


def _files(version: str, marker: str) -> dict:
    if IS_WIN:
        return {f"{APP}/{APP}.exe": (b"MZ sahte " + marker.encode(), 0o755),
                f"{APP}/_internal/surum.txt": (version.encode() + b"\n", 0o644)}
    if IS_MAC:
        return {f"{APP}.app/Contents/MacOS/{APP}": (b"#!/bin/sh\nexit 0\n# " + marker.encode(), 0o755),
                f"{APP}.app/Contents/Resources/surum.txt": (version.encode() + b"\n", 0o644)}
    return {f"{APP}/{APP}": (b"#!/bin/sh\nexit 0\n# " + marker.encode(), 0o755),
            f"{APP}/_internal/surum.txt": (version.encode() + b"\n", 0o644)}


def _build(dirpath: Path, version: str, marker: str, *, corrupt_sha=False, not_archive=False, extra=None) -> Path:
    dirpath.mkdir(parents=True, exist_ok=True)
    name = _asset_name()
    out = dirpath / name
    files = dict(_files(version, marker))
    files.update(extra or {})
    if not_archive:
        out.write_bytes(b"bu bir arsiv degil")
    elif name.endswith(".zip"):
        with zipfile.ZipFile(out, "w") as z:
            for n, (data, mode) in files.items():
                info = zipfile.ZipInfo(n)
                info.external_attr = (0o100000 | mode) << 16
                z.writestr(info, data)
    else:
        with tarfile.open(out, "w:gz") as t:
            for n, (data, mode) in files.items():
                info = tarfile.TarInfo(n)
                info.size, info.mode = len(data), mode
                t.addfile(info, io.BytesIO(data))
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    if corrupt_sha:
        digest = "0" * 64
    (dirpath / "SHA256SUMS.txt").write_text(f"{digest}  {name}\n{'1' * 64}  baska-dosya.zip\n", encoding="utf-8")
    return dirpath


def _install_dir(home: Path) -> Path:
    if IS_WIN:
        return home / "Programs" / APP
    return home / "Applications" / f"{APP}.app" if IS_MAC else home / ".local" / "opt" / APP


def _marker_file(home: Path) -> Path:
    d = _install_dir(home)
    return d / f"{APP}.exe" if IS_WIN else d / "Contents" / "MacOS" / APP if IS_MAC else d / APP


def _run(home: Path, source: Path, tag: str, **extra_env):
    env = {k: v for k, v in os.environ.items() if not k.startswith("ALACAKARANLIK_")}
    env.update({"ALACAKARANLIK_TEST": "1", "ALACAKARANLIK_TAG": tag, "ALACAKARANLIK_SOURCE": str(source)})
    env.update(extra_env)
    if IS_WIN:
        env["ALACAKARANLIK_INSTALL_BASE"] = str(home / "Programs")
        env["APPDATA"] = str(home / "Roaming")
        # Win+R ile çalıştırılmış gibi temiz ortam: CI'daki PowerShell 7'nin modül yolu Windows PowerShell 5.1'e geçmesin
        env.pop("PSModulePath", None)
        cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "kur.ps1")]
    else:
        env["HOME"] = str(home)
        cmd = ["bash", str(ROOT / "kur.sh")]
    r = subprocess.run(cmd, env=env, capture_output=True, timeout=300)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def _user_data(home: Path) -> Path:
    if IS_WIN:
        d = home / "Roaming" / APP
    elif IS_MAC:
        d = home / "Library" / "Application Support" / APP
    else:
        d = home / ".local" / "share" / APP
    d.mkdir(parents=True, exist_ok=True)
    (d / "sponsormail.sqlite3").write_bytes(b"KULLANICI VERISI")
    return d


def _scenarios():
    return pytest.mark.parametrize("platform_ok", [pytest.param(True, marks=windows_only, id="kur.ps1"),
                                                   pytest.param(True, marks=posix_only, id="kur.sh")])


@_scenarios()
def test_fresh_install_and_update_keep_user_data(tmp_path, platform_ok):
    home = tmp_path / "ev"
    data = _user_data(home)
    code, out = _run(home, _build(tmp_path / "r1", "9.9.8", "ESKI"), "v9.9.8")
    assert code == 0, out
    assert b"ESKI" in _marker_file(home).read_bytes()
    code, out = _run(home, _build(tmp_path / "r2", "9.9.9", "YENI"), "v9.9.9")
    assert code == 0, out
    assert b"YENI" in _marker_file(home).read_bytes()
    assert (data / "sponsormail.sqlite3").read_bytes() == b"KULLANICI VERISI"     # veriye dokunulmadı
    leftovers = [p.name for p in _install_dir(home).parent.iterdir() if ".eski-" in p.name or ".yeni-" in p.name]
    assert leftovers == []


@_scenarios()
@pytest.mark.parametrize("kind", ["sha", "surum", "bozuk_arsiv", "kotu_yol", "yer_degistirme"])
def test_failed_update_keeps_previous_version(tmp_path, platform_ok, kind):
    home = tmp_path / "ev"
    data = _user_data(home)
    code, out = _run(home, _build(tmp_path / "r1", "9.9.8", "ESKI"), "v9.9.8")
    assert code == 0, out
    env = {}
    if kind == "sha":
        src = _build(tmp_path / "r2", "9.9.9", "YENI", corrupt_sha=True)
    elif kind == "surum":
        src = _build(tmp_path / "r2", "9.9.7", "YENI")              # paket içi sürüm etiketle uyuşmuyor
    elif kind == "bozuk_arsiv":
        src = _build(tmp_path / "r2", "9.9.9", "YENI", not_archive=True)
    elif kind == "kotu_yol":
        src = _build(tmp_path / "r2", "9.9.9", "YENI", extra={"../disari.txt": (b"x", 0o644)})
    else:
        src = _build(tmp_path / "r2", "9.9.9", "YENI")
        env["ALACAKARANLIK_TEST_FAIL_SWAP"] = "1"
    code, out = _run(home, src, "v9.9.9", **env)
    assert code != 0 and "HATA" in out
    assert b"ESKI" in _marker_file(home).read_bytes()                # eski çalışır sürüm yerinde
    assert (data / "sponsormail.sqlite3").read_bytes() == b"KULLANICI VERISI"
    assert not (home / "disari.txt").exists() and not (tmp_path / "disari.txt").exists()
    names = [p.name for p in _install_dir(home).parent.iterdir()]
    assert not any(".yeni-" in n for n in names)


@_scenarios()
def test_interrupted_previous_update_is_recovered(tmp_path, platform_ok):
    home = tmp_path / "ev"
    code, out = _run(home, _build(tmp_path / "r1", "9.9.8", "ESKI"), "v9.9.8")
    assert code == 0, out
    inst = _install_dir(home)
    inst.rename(inst.with_name(inst.name + ".eski-kesinti"))         # güncelleme yer değiştirirken kesildi
    assert not inst.exists()
    code, out = _run(home, _build(tmp_path / "r2", "9.9.9", "YENI", corrupt_sha=True), "v9.9.9")
    assert code != 0                                                  # yeni paket bozuk...
    assert b"ESKI" in _marker_file(home).read_bytes()                # ...ama önce eski sürüm geri kondu
    assert not any(".eski-" in p.name for p in inst.parent.iterdir())


def test_install_scripts_never_touch_user_data_paths():
    for f in ("kur.ps1", "kur.sh"):
        text = (ROOT / f).read_text(encoding="utf-8")
        code = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
        # program %LOCALAPPDATA%\\Programs altına kurulur; kullanıcı verisi (%APPDATA% = Roaming) hiç geçmemeli
        assert "$env:APPDATA" not in code and "Application Support" not in code
        assert ".local/share/AlacakaranlikSponsor" not in code
    assert all(ord(c) < 128 for c in (ROOT / "kur.ps1").read_text(encoding="utf-8"))   # irm | iex için ASCII
