#!/usr/bin/env bash
# Alacakaranlık Sponsor — macOS / Linux kurulum ve güncelleme
#
# Kullanım: Terminal'i açın (Mac: Cmd+Boşluk → "Terminal"), aşağıdaki satırı yapıştırın, Enter'a basın:
#
#   curl -fsSL https://raw.githubusercontent.com/Eren-Can-Donertas/alacakaranlik-sponsor/main/kur.sh | bash
#
# Ne yapar: hazır programı GitHub'dan indirir, kurar (Mac: ~/Applications, Linux: ~/.local/opt), masaüstüne
# kısayol koyar ve programı açar. Yönetici şifresi gerekmez. Aynı satırı tekrar çalıştırmak programı günceller;
# verileriniz silinmez (Mac: ~/Library/Application Support/AlacakaranlikSponsor, Linux: ~/.local/share/AlacakaranlikSponsor).
set -euo pipefail

REPO="Eren-Can-Donertas/alacakaranlik-sponsor"
APP="AlacakaranlikSponsor"
TITLE="Alacakaranlık Sponsor"
# İndirme adresi (yalnız test için değiştirilebilir)
BASE_URL="${ALACAKARANLIK_BASE_URL:-https://github.com/$REPO/releases/latest/download}"

say() { printf '  %s\n' "$*"; }

main() {
  local os asset
  os="$(uname -s)"
  case "$os" in
    Darwin)
      asset="$APP-macos.zip"
      if [ "$(uname -m)" != "arm64" ]; then
        say "Bu Mac Intel işlemcili. Şimdilik yalnız Apple Silicon (M1/M2/M3/M4) Mac'ler destekleniyor."
        say "Koordinatöre haber verin."
        exit 1
      fi ;;
    Linux) asset="$APP-linux.tar.gz" ;;
    *) say "Bu işletim sistemi desteklenmiyor: $os"; exit 1 ;;
  esac
  # süreç adı 15 karakterle kısaltıldığından tam yola bakılır (Linux: .../AlacakaranlikSponsor/AlacakaranlikSponsor,
  # Mac: .../MacOS/AlacakaranlikSponsor)
  if pgrep -f "/$APP\$" >/dev/null 2>&1; then
    say "Program şu an açık. Önce kapatın, sonra aynı satırı tekrar çalıştırın."
    exit 1
  fi

  tmp="$(mktemp -d)"
  trap 'rm -rf "${tmp:-}"' EXIT
  say ""
  say "$TITLE kuruluyor…"
  say "[1/3] İndiriliyor (internet hızına göre 1-2 dakika sürebilir)…"
  curl -fL --progress-bar "$BASE_URL/$asset" -o "$tmp/$asset"
  say "[2/3] Açılıyor…"

  if [ "$os" = "Darwin" ]; then
    local dest="$HOME/Applications"
    mkdir -p "$dest"
    rm -rf "$dest/$APP.app"
    ditto -x -k "$tmp/$asset" "$dest"
    xattr -dr com.apple.quarantine "$dest/$APP.app" 2>/dev/null || true
    say "[3/3] Masaüstü kısayolu oluşturuluyor…"
    ln -sfn "$dest/$APP.app" "$HOME/Desktop/$TITLE.app"
    say ""
    say "Tamam! Program açılıyor. Sonraki seferlerde masaüstündeki '$TITLE' simgesine tıklayın."
    open "$dest/$APP.app"
  else
    local base="$HOME/.local/opt" dest apps desk entry
    dest="$base/$APP"
    mkdir -p "$base"
    rm -rf "$dest"
    tar -xzf "$tmp/$asset" -C "$base"
    say "[3/3] Uygulama menüsü ve masaüstü kısayolu oluşturuluyor…"
    apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
    mkdir -p "$apps"
    entry="$apps/alacakaranlik-sponsor.desktop"
    cat > "$entry" <<DESKTOP
[Desktop Entry]
Type=Application
Name=$TITLE
Comment=Alacakaranlık İHA Takımı sponsorluk mailleri
Exec="$dest/$APP"
Icon=$dest/_internal/sponsormail/assets/icon.png
Terminal=false
Categories=Office;Email;
StartupWMClass=$APP
DESKTOP
    chmod +x "$entry"
    update-desktop-database "$apps" >/dev/null 2>&1 || true
    desk="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
    [ -n "$desk" ] || desk="$HOME/Desktop"
    if [ -d "$desk" ]; then
      cp "$entry" "$desk/"
      chmod +x "$desk/alacakaranlik-sponsor.desktop"
      gio set "$desk/alacakaranlik-sponsor.desktop" metadata::trusted true >/dev/null 2>&1 || true
    fi
    if command -v ldconfig >/dev/null 2>&1 && ! ldconfig -p 2>/dev/null | grep -q 'libxcb-cursor.so.0'; then
      say "Not: Program açılmazsa şu paketi kurun:  sudo apt install libxcb-cursor0"
    fi
    say ""
    say "Tamam! Program açılıyor. Sonraki seferlerde uygulama menüsünde veya masaüstünde '$TITLE'."
    nohup "$dest/$APP" >/dev/null 2>&1 &
  fi
}

main "$@"
