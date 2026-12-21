#!/usr/bin/env bash
# Kaynak koddan çalıştırma (geliştiriciler için). Takım üyeleri README.md'deki tek satırlık kurulumu kullanır.
#   ./start.sh          gerçek veriler (~/.local/share/AlacakaranlikSponsor)
#   ./start.sh --demo   ayrı demo verisi + sahte gönderim
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
export PIP_CACHE_DIR="$PWD/.cache/pip"
export PYTHONPYCACHEPREFIX="$PWD/.cache/pycache"
if [ ! -x .venv/bin/python ]; then
  echo "Sanal ortam kuruluyor (.venv)…"
  python3 -m venv .venv
  .venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt
fi
exec .venv/bin/python -m sponsormail "$@"
