#!/usr/bin/env bash
# Alacakaranlık Sponsor — macOS / Linux kurulum ve güncelleme
#
# Kullanım: Terminal'i açın (Mac: Cmd+Boşluk → "Terminal"), aşağıdaki satırı yapıştırın, Enter'a basın:
#
#   curl -fsSL https://raw.githubusercontent.com/Eren-Can-Donertas/alacakaranlik-sponsor/main/kur.sh | bash
#
# Ne yapar (sırayla, her adım doğrulanır):
#   1. Yarım kalmış önceki bir kurulum varsa önce eski çalışır sürümü geri koyar.
#   2. En son sürümü ve paketi benzersiz bir geçici klasöre indirir.
#   3. Paketin SHA-256 değerini sürümle yayınlanan SHA256SUMS.txt ile karşılaştırır.
#   4. Paketi ayrı bir hazırlık klasörüne açar; programı ve sürüm dosyasını doğrular.
#   5. Ancak bundan sonra eski kurulumu kenara alıp yenisini yerine koyar; bir adım başarısız olursa eski kurulum
#      olduğu gibi kalır.
# Yönetici şifresi gerekmez. Kullanıcı verilerine (Mac: ~/Library/Application Support/AlacakaranlikSponsor,
# Linux: ~/.local/share/AlacakaranlikSponsor) hiç dokunulmaz.
#
# Test/ileri düzey ortam değişkenleri: ALACAKARANLIK_TAG (sürüm etiketi), ALACAKARANLIK_SOURCE (indirmek yerine
# paketlerin bulunduğu yerel klasör), ALACAKARANLIK_TEST=1 (kısayol oluşturma ve programı başlatma yok).
set -euo pipefail

REPO="Eren-Can-Donertas/alacakaranlik-sponsor"
APP="AlacakaranlikSponsor"
TITLE="Alacakaranlık Sponsor"

say() { printf '  %s\n' "$*"; }
fail() {
  say "HATA: $*"
  say "Önceki kurulumunuz (varsa) değiştirilmedi. İnternet bağlantınızı kontrol edip tekrar deneyin;"
  say "olmazsa bu ekranın fotoğrafını koordinatöre gönderin."
  exit 1
}

get_asset() {   # ad hedef
  if [ -n "${ALACAKARANLIK_SOURCE:-}" ]; then
    cp "$ALACAKARANLIK_SOURCE/$1" "$2"
  else
    curl -fL --progress-bar "https://github.com/$REPO/releases/download/$TAG/$1" -o "$2"
  fi
}

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | awk '{print $1}'
  else shasum -a 256 "$1" | awk '{print $1}'; fi
}

free_kb() { df -Pk "$1" 2>/dev/null | awk 'NR==2 {print $4}'; }

main() {
  local os asset base dest exe_rel ver_glob
  os="$(uname -s)"
  case "$os" in
    Darwin)
      asset="$APP-macos.zip"
      if [ "$(uname -m)" != "arm64" ] && [ -z "${ALACAKARANLIK_TEST:-}" ]; then
        say "Bu Mac Intel işlemcili. Şimdilik yalnız Apple Silicon (M1/M2/M3/M4) Mac'ler destekleniyor."
        say "Koordinatöre haber verin."
        exit 1
      fi
      base="$HOME/Applications"; dest="$base/$APP.app"; exe_rel="$APP.app/Contents/MacOS/$APP" ;;
    Linux)
      asset="$APP-linux.tar.gz"
      base="$HOME/.local/opt"; dest="$base/$APP"; exe_rel="$APP/$APP" ;;
    *) say "Bu işletim sistemi desteklenmiyor: $os"; exit 1 ;;
  esac
  mkdir -p "$base"
  say ""
  say "$TITLE kuruluyor…"

  # 1) yarım kalmış önceki kurulumu kurtar: program yoksa en yeni yedek geri konur
  local newest
  newest="$(ls -1dt "$dest".eski-* 2>/dev/null | head -n 1 || true)"
  if [ -n "$newest" ] && [ ! -x "$base/$exe_rel" ]; then
    rm -rf "$dest"
    mv "$newest" "$dest"
    say "Yarım kalmış önceki bir kurulum bulundu; eski çalışır sürüm geri yerine kondu."
  fi
  rm -rf "$dest".eski-* "$base"/."$APP".yeni-* 2>/dev/null || true

  # süreç adı 15 karakterle kısaltıldığından tam yola bakılır
  if pgrep -f "/$APP\$" >/dev/null 2>&1; then
    say "Program şu an açık. Önce kapatın, sonra aynı satırı tekrar çalıştırın."
    exit 1
  fi

  # 2) sürüm ve indirme
  if [ -n "${ALACAKARANLIK_TAG:-}" ]; then
    TAG="$ALACAKARANLIK_TAG"
  else
    TAG="$(curl -fsSL -H 'Accept: application/vnd.github+json' "https://api.github.com/repos/$REPO/releases/latest" \
           | sed -n 's/.*"tag_name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)" || true
  fi
  printf '%s' "${TAG:-}" | grep -Eq '^v[0-9]+\.[0-9]+\.[0-9]+$' || fail "Sürüm bilgisi alınamadı (${TAG:-boş})."
  local version="${TAG#v}"
  WORK="$(mktemp -d)"
  STAGE="$(mktemp -d "$base/.$APP.yeni-XXXXXX")"
  trap 'rm -rf "${WORK:-}" "${STAGE:-}"' EXIT
  local avail
  avail="$(free_kb "$WORK")"
  [ -z "$avail" ] || [ "$avail" -ge 307200 ] || fail "Diskte yeterli boş yer yok (en az 300 MB gerekli)."
  say "[1/4] Sürüm $version indiriliyor (internet hızına göre 1-2 dakika sürebilir)…"
  get_asset "$asset" "$WORK/$asset" || fail "Paket indirilemedi."
  get_asset "SHA256SUMS.txt" "$WORK/SHA256SUMS.txt" || fail "Doğrulama dosyası indirilemedi."

  # 3) bütünlük
  say "[2/4] Paketin bütünlüğü doğrulanıyor (SHA-256)…"
  local expected actual
  expected="$(awk -v f="$asset" '{n=$2; sub(/^\*/, "", n)} n==f && length($1)==64 {print tolower($1)}' "$WORK/SHA256SUMS.txt" | head -n 1)"
  [ -n "$expected" ] || fail "Doğrulama dosyasında $asset bulunamadı."
  actual="$(sha256_of "$WORK/$asset" | tr 'A-F' 'a-f')"
  [ "$actual" = "$expected" ] || fail "İndirilen paket bozuk veya değiştirilmiş (SHA-256 uyuşmuyor)."
  local listing
  if [ "$os" = "Darwin" ]; then listing="$(zipinfo -1 "$WORK/$asset" 2>/dev/null)" || fail "Paket açılamadı (bozuk ZIP)."
  else listing="$(tar -tzf "$WORK/$asset" 2>/dev/null)" || fail "Paket açılamadı (bozuk arşiv)."; fi
  if printf '%s\n' "$listing" | grep -Eq '(^/|(^|/)\.\.(/|$))'; then fail "Pakette güvenli olmayan yol var."; fi
  avail="$(free_kb "$base")"
  [ -z "$avail" ] || [ "$avail" -ge 409600 ] || fail "Diskte yeterli boş yer yok (en az 400 MB gerekli)."

  # 4) hazırlık klasöründe aç ve doğrula
  say "[3/4] Yeni sürüm hazırlanıyor…"
  if [ "$os" = "Darwin" ]; then ditto -x -k "$WORK/$asset" "$STAGE" || fail "Paket açılamadı."
  else tar -xzf "$WORK/$asset" -C "$STAGE" || fail "Paket açılamadı."; fi
  [ -x "$STAGE/$exe_rel" ] || fail "Pakette program dosyası yok."
  local verfile pkgver
  verfile="$(find "$STAGE/$(dirname "$exe_rel" | cut -d/ -f1)" -name surum.txt -type f 2>/dev/null | head -n 1)"
  [ -n "$verfile" ] || fail "Pakette sürüm dosyası yok."
  pkgver="$(tr -d '[:space:]' < "$verfile")"
  [ "$pkgver" = "$version" ] || fail "Paket sürümü beklenenden farklı ($pkgver, beklenen $version)."
  [ "$os" = "Darwin" ] && xattr -dr com.apple.quarantine "$STAGE/$APP.app" 2>/dev/null || true

  # 5) yer değiştir: önce eskiyi kenara al, sonra yeniyi koy; olmazsa eskiyi geri koy
  say "[4/4] Yeni sürüm yerine konuyor…"
  local old=""
  if [ -e "$dest" ]; then
    old="$dest.eski-$$-$RANDOM"
    mv "$dest" "$old"
  fi
  local newdir="$STAGE/$(printf '%s' "$exe_rel" | cut -d/ -f1)"
  if [ -n "${ALACAKARANLIK_TEST_FAIL_SWAP:-}" ] || ! mv "$newdir" "$dest"; then
    if [ -n "$old" ] && [ -e "$old" ]; then rm -rf "$dest"; mv "$old" "$dest"; fi
    fail "Yeni sürüm yerine konamadı."
  fi
  [ -z "$old" ] || rm -rf "$old"

  if [ -z "${ALACAKARANLIK_TEST:-}" ]; then
    if [ "$os" = "Darwin" ]; then
      ln -sfn "$dest" "$HOME/Desktop/$TITLE.app" 2>/dev/null || true
    else
      local apps desk entry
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
    fi
  fi
  say ""
  say "Tamam! Sürüm $version kuruldu. Sonraki seferlerde masaüstündeki '$TITLE' simgesine tıklayın."
  if [ -z "${ALACAKARANLIK_TEST:-}" ]; then
    if [ "$os" = "Darwin" ]; then open "$dest"; else nohup "$dest/$APP" >/dev/null 2>&1 & fi
  fi
}

main "$@"
