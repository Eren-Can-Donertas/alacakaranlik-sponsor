# Alacakaranlik Sponsor - Windows kurulum / guncelleme
#
# Kullanim: Windows + R tuslarina basin, asagidaki satiri yapistirin, Enter'a basin
# (PowerShell veya Komut Istemi'ne yapistirmak da olur):
#
#   powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Eren-Can-Donertas/alacakaranlik-sponsor/main/kur.ps1 | iex"
#
# Ne yapar (sirayla, her adim dogrulanir):
#   1. Yarim kalmis onceki bir kurulum varsa once eski calisir surumu geri koyar.
#   2. En son surumu ve paketi benzersiz bir gecici klasore indirir.
#   3. Paketin SHA-256 degerini surumle yayinlanan SHA256SUMS.txt ile karsilastirir.
#   4. Paketi ayri bir hazirlik klasorune acar; programi ve surum dosyasini dogrular.
#   5. Ancak bundan sonra eski kurulumu kenara alip yenisini yerine koyar. Bir adim basarisiz olursa
#      eski kurulum oldugu gibi kalir.
# Yonetici izni gerekmez. Kullanici verilerine (%APPDATA%\AlacakaranlikSponsor) hic dokunulmaz.
# (Bu dosya bilerek yalniz ASCII karakter icerir.)
#
# Test/ileri duzey ortam degiskenleri: ALACAKARANLIK_TAG (surum etiketi), ALACAKARANLIK_SOURCE (indirmek yerine
# paketlerin bulundugu yerel klasor), ALACAKARANLIK_INSTALL_BASE (kurulum ust klasoru), ALACAKARANLIK_TEST=1
# (kisayol olusturma, programi baslatma ve Enter bekleme yok).

function Install-AlacakaranlikSponsor {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    } catch {}

    $Repo  = 'Eren-Can-Donertas/alacakaranlik-sponsor'
    $App   = 'AlacakaranlikSponsor'
    $Title = 'Alacakaranlik Sponsor'
    $Asset = "$App-windows.zip"
    $Test  = [bool]$env:ALACAKARANLIK_TEST
    $Base  = if ($env:ALACAKARANLIK_INSTALL_BASE) { $env:ALACAKARANLIK_INSTALL_BASE } else { Join-Path $env:LOCALAPPDATA 'Programs' }
    $Dest  = Join-Path $Base $App
    $Exe   = Join-Path $Dest "$App.exe"
    $Id    = [guid]::NewGuid().ToString('N')
    $Work  = Join-Path ([IO.Path]::GetTempPath()) "$App-kurulum-$Id"
    $Stage = Join-Path $Base "$App.yeni-$Id"
    $Old   = $null
    $Tag   = $null

    function Say($m, $c = 'Gray') { Write-Host "  $m" -ForegroundColor $c }
    function Pause-IfUser { if (-not $Test) { Read-Host '  Kapatmak icin Enter' | Out-Null } }
    function Fail($m) {
        Say "HATA: $m" 'Red'
        Say 'Onceki kurulumunuz (varsa) degistirilmedi. Internet baglantinizi kontrol edip tekrar deneyin;'
        Say 'olmazsa bu ekranin fotografini koordinatore gonderin.'
        Pause-IfUser
        return $false
    }
    function Get-Asset($name, $out) {
        if ($env:ALACAKARANLIK_SOURCE) {
            Copy-Item -LiteralPath (Join-Path $env:ALACAKARANLIK_SOURCE $name) -Destination $out
        } else {
            Invoke-WebRequest -Uri "https://github.com/$Repo/releases/download/$Tag/$name" -OutFile $out -UseBasicParsing
        }
    }
    # Get-FileHash / Expand-Archive betik modullerine dayanir; ortam degiskenleri (PSModulePath) farkli bir
    # PowerShell surumunden geliyorsa yuklenemeyebilir. Bu yuzden SHA-256 ve ZIP acma dogrudan .NET ile yapilir.
    function Get-Sha256($path) {
        $sha = [Security.Cryptography.SHA256]::Create()
        $fs = [IO.File]::OpenRead($path)
        try { $bytes = $sha.ComputeHash($fs) } finally { $fs.Dispose(); $sha.Dispose() }
        return ([BitConverter]::ToString($bytes) -replace '-', '').ToLower()
    }
    function Get-Free($path) {
        try { return (Get-PSDrive -Name ([IO.Path]::GetPathRoot($path).Substring(0, 1)) -ErrorAction Stop).Free } catch { return $null }
    }

    Write-Host ''
    Say "$Title kuruluyor..." 'Cyan'
    New-Item -ItemType Directory -Force -Path $Base | Out-Null

    # 1) yarim kalmis bir onceki kurulumu kurtar (program dosyasi yoksa en yeni yedek geri konur)
    $leftovers = @(Get-ChildItem -LiteralPath $Base -Directory -Filter "$App.eski-*" -ErrorAction SilentlyContinue |
                   Sort-Object LastWriteTime -Descending)
    if ($leftovers.Count -gt 0 -and -not (Test-Path -LiteralPath $Exe)) {
        if (Test-Path -LiteralPath $Dest) { Remove-Item -LiteralPath $Dest -Recurse -Force }
        [IO.Directory]::Move($leftovers[0].FullName, $Dest)
        Say 'Yarim kalmis onceki bir kurulum bulundu; eski calisir surum geri yerine kondu.' 'Yellow'
        $leftovers = @($leftovers | Select-Object -Skip 1)
    }
    foreach ($d in @($leftovers) + @(Get-ChildItem -LiteralPath $Base -Directory -Filter "$App.yeni-*" -ErrorAction SilentlyContinue)) {
        if ($d) { Remove-Item -LiteralPath $d.FullName -Recurse -Force -ErrorAction SilentlyContinue }
    }

    if (Get-Process -Name $App -ErrorAction SilentlyContinue) {
        Say 'Program su an acik. Once programi kapatin, sonra ayni satiri tekrar calistirin.' 'Yellow'
        Pause-IfUser
        return $false
    }

    try {
        # 2) surum ve indirme
        if ($env:ALACAKARANLIK_TAG) { $Tag = $env:ALACAKARANLIK_TAG } else {
            $rel = Invoke-RestMethod -Uri "https://api.github.com/repos/$Repo/releases/latest" `
                   -Headers @{ 'User-Agent' = "$App-kurulum"; 'Accept' = 'application/vnd.github+json' }
            $Tag = [string]$rel.tag_name
        }
        if ($Tag -notmatch '^v\d+\.\d+\.\d+$') { return (Fail "Surum bilgisi alinamadi ($Tag).") }
        $Version = $Tag.Substring(1)
        Say "[1/4] Surum $Version indiriliyor (internet hizina gore 1-2 dakika surebilir)..."
        New-Item -ItemType Directory -Force -Path $Work | Out-Null
        $tempFree = Get-Free $Work
        if ($tempFree -and $tempFree -lt 300MB) { return (Fail 'Diskte yeterli bos yer yok (en az 300 MB gerekli).') }
        $Zip = Join-Path $Work $Asset
        $Sums = Join-Path $Work 'SHA256SUMS.txt'
        Get-Asset $Asset $Zip
        Get-Asset 'SHA256SUMS.txt' $Sums

        # 3) butunluk
        Say '[2/4] Paketin butunlugu dogrulaniyor (SHA-256)...'
        $expected = $null
        foreach ($line in Get-Content -LiteralPath $Sums) {
            if ($line -match '^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$' -and $Matches[2] -eq $Asset) { $expected = $Matches[1].ToLower() }
        }
        if (-not $expected) { return (Fail "Dogrulama dosyasinda $Asset bulunamadi.") }
        $actual = Get-Sha256 $Zip
        if ($actual -ne $expected) { return (Fail 'Indirilen paket bozuk veya degistirilmis (SHA-256 uyusmuyor).') }
        $need = 0
        try {
            Add-Type -AssemblyName System.IO.Compression.FileSystem
            $za = [IO.Compression.ZipFile]::OpenRead($Zip)
        } catch { return (Fail "Paket acilamadi (bozuk ZIP): $($_.Exception.Message)") }
        try {
            foreach ($e in $za.Entries) {
                if ($e.FullName -match '(^|[\\/])\.\.([\\/]|$)' -or $e.FullName -match '^[\\/]' -or $e.FullName -match ':') {
                    return (Fail "Pakette guvenli olmayan yol: $($e.FullName)")
                }
                $need += $e.Length
            }
        } finally { $za.Dispose() }
        $baseFree = Get-Free $Base
        if ($baseFree -and $baseFree -lt ($need * 2 + 50MB)) { return (Fail 'Diskte yeterli bos yer yok.') }

        # 4) hazirlik klasorunde ac ve dogrula
        Say '[3/4] Yeni surum hazirlaniyor...'
        try {
            [IO.Compression.ZipFile]::ExtractToDirectory($Zip, $Stage)
        } catch { return (Fail "Paket acilamadi: $($_.Exception.Message)") }
        $NewDir = Join-Path $Stage $App
        $NewExe = Join-Path $NewDir "$App.exe"
        $VerFile = Join-Path $NewDir '_internal\surum.txt'
        if (-not (Test-Path -LiteralPath $NewExe)) { return (Fail 'Pakette program dosyasi yok.') }
        if (-not (Test-Path -LiteralPath $VerFile)) { return (Fail 'Pakette surum dosyasi yok.') }
        $pkgVer = (Get-Content -LiteralPath $VerFile -Raw).Trim()
        if ($pkgVer -ne $Version) { return (Fail "Paket surumu beklenenden farkli ($pkgVer, beklenen $Version).") }

        # 5) yer degistir: once eskiyi kenara al, sonra yeniyi koy; olmazsa eskiyi geri koy
        Say '[4/4] Yeni surum yerine konuyor...'
        if (Test-Path -LiteralPath $Dest) {
            $Old = "$Dest.eski-$Id"
            [IO.Directory]::Move($Dest, $Old)
        }
        try {
            if ($env:ALACAKARANLIK_TEST_FAIL_SWAP) { throw 'test: yer degistirme hatasi' }
            [IO.Directory]::Move($NewDir, $Dest)
        } catch {
            if ($Old -and (Test-Path -LiteralPath $Old)) {
                if (Test-Path -LiteralPath $Dest) { Remove-Item -LiteralPath $Dest -Recurse -Force -ErrorAction SilentlyContinue }
                [IO.Directory]::Move($Old, $Dest)
                $Old = $null
            }
            return (Fail "Yeni surum yerine konamadi: $($_.Exception.Message)")
        }
    } catch {
        return (Fail $_.Exception.Message)
    } finally {
        Remove-Item -LiteralPath $Work -Recurse -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $Stage -Recurse -Force -ErrorAction SilentlyContinue
        if ($Old -and (Test-Path -LiteralPath $Exe)) { Remove-Item -LiteralPath $Old -Recurse -Force -ErrorAction SilentlyContinue }
    }

    if (-not $Test) {
        $Shell = New-Object -ComObject WScript.Shell
        foreach ($Folder in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {
            if (-not $Folder) { continue }
            $Link = $Shell.CreateShortcut((Join-Path $Folder "$Title.lnk"))
            $Link.TargetPath = $Exe
            $Link.WorkingDirectory = $Dest
            $Link.IconLocation = "$Exe,0"
            $Link.Description = 'Alacakaranlik IHA Takimi sponsorluk mailleri'
            $Link.Save()
        }
    }
    Write-Host ''
    Say "Tamam! Surum $Version kuruldu. Sonraki seferlerde masaustundeki '$Title' simgesine tiklayin." 'Green'
    if (-not $Test) { Start-Process -FilePath $Exe -WorkingDirectory $Dest }
    return $true
}

$ok = Install-AlacakaranlikSponsor
if ($env:ALACAKARANLIK_TEST) { if ($ok -eq $true) { exit 0 } else { exit 1 } }
