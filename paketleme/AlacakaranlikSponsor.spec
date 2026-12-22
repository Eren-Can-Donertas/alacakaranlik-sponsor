# -*- mode: python ; coding: utf-8 -*-
# Paketleme tanımı: python -m PyInstaller --noconfirm paketleme/AlacakaranlikSponsor.spec
# Çıktı: dist/AlacakaranlikSponsor/ (Windows/Linux) veya dist/AlacakaranlikSponsor.app (macOS)
import sys
from pathlib import Path

import re

ROOT = Path(SPECPATH).parent
NAME = "AlacakaranlikSponsor"
# Sürüm tek kaynaktan (sponsormail/__init__.py) okunur ve pakete surum.txt olarak konur; kurulum betikleri bunu
# yayın etiketiyle karşılaştırır.
VERSION = re.search(r'__version__ = "([^"]+)"', (ROOT / "sponsormail" / "__init__.py").read_text(encoding="utf-8")).group(1)
SURUM = ROOT / "build" / "surum.txt"
SURUM.parent.mkdir(parents=True, exist_ok=True)
SURUM.write_text(VERSION + "\n", encoding="utf-8")

a = Analysis(
    [str(ROOT / "paketleme" / "baslat.py")],
    pathex=[str(ROOT)],
    datas=[(str(ROOT / "sponsormail" / "assets"), "sponsormail/assets"), (str(SURUM), ".")],
    hiddenimports=[],
    excludes=["tkinter", "pytest", "_pytest", "unittest", "pydoc_data"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    console=False,               # siyah komut penceresi açılmasın
    icon=str(ROOT / "paketleme" / "ikon.png"),   # Pillow ile .ico/.icns'e çevrilir
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name=NAME, upx=False)
if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name=f"{NAME}.app",
        icon=str(ROOT / "paketleme" / "ikon.png"),
        bundle_identifier="com.alacakaranlikiha.sponsor",
        version=VERSION,
        info_plist={"CFBundleDisplayName": "Alacakaranlık Sponsor", "CFBundleName": "Alacakaranlık Sponsor",
                    "CFBundleShortVersionString": VERSION, "CFBundleVersion": VERSION,
                    "NSHighResolutionCapable": True, "LSApplicationCategoryType": "public.app-category.productivity"},
    )
