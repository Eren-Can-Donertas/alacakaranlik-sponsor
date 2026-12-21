# Alacakaranlik Sponsor - Windows kurulum / guncelleme
#
# Kullanim: Windows + R tuslarina basin, asagidaki satiri yapistirin, Enter'a basin
# (PowerShell veya Komut Istemi'ne yapistirmak da olur):
#
#   powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Eren-Can-Donertas/alacakaranlik-sponsor/main/kur.ps1 | iex"
#
# Ne yapar: hazir programi GitHub'dan indirir, %LOCALAPPDATA%\Programs\AlacakaranlikSponsor altina acar,
# Masaustu ve Baslat menusune kisayol koyar ve programi acar. Yonetici izni gerekmez.
# Ayni satiri tekrar calistirmak programi gunceller; verileriniz (%APPDATA%\AlacakaranlikSponsor) silinmez.
# (Bu dosya bilerek yalniz ASCII karakter icerir.)

function Install-AlacakaranlikSponsor {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    } catch {}

    $Repo  = 'Eren-Can-Donertas/alacakaranlik-sponsor'
    $App   = 'AlacakaranlikSponsor'
    $Title = 'Alacakaranlik Sponsor'
    $Base  = Join-Path $env:LOCALAPPDATA 'Programs'
    $Dest  = Join-Path $Base $App
    $Exe   = Join-Path $Dest "$App.exe"
    $Zip   = Join-Path $env:TEMP ("$App-" + [guid]::NewGuid().ToString('N') + '.zip')

    Write-Host ''
    Write-Host "  $Title kuruluyor..." -ForegroundColor Cyan

    if (Get-Process -Name $App -ErrorAction SilentlyContinue) {
        Write-Host '  Program su an acik. Once programi kapatin, sonra ayni satiri tekrar calistirin.' -ForegroundColor Yellow
        Read-Host '  Kapatmak icin Enter'
        return
    }
    try {
        Write-Host '  [1/3] Indiriliyor (internet hizina gore 1-2 dakika surebilir)...'
        Invoke-WebRequest -Uri "https://github.com/$Repo/releases/latest/download/$App-windows.zip" -OutFile $Zip -UseBasicParsing
        Write-Host '  [2/3] Aciliyor...'
        New-Item -ItemType Directory -Force -Path $Base | Out-Null
        if (Test-Path $Dest) { Remove-Item -Recurse -Force $Dest }
        Expand-Archive -Path $Zip -DestinationPath $Base -Force
    } catch {
        Write-Host "  HATA: $($_.Exception.Message)" -ForegroundColor Red
        Write-Host '  Internet baglantinizi kontrol edip tekrar deneyin; olmazsa bu ekranin fotografini koordinatore gonderin.'
        Read-Host '  Kapatmak icin Enter'
        return
    } finally {
        Remove-Item -Force $Zip -ErrorAction SilentlyContinue
    }
    if (-not (Test-Path $Exe)) {
        Write-Host "  HATA: $Exe bulunamadi." -ForegroundColor Red
        Read-Host '  Kapatmak icin Enter'
        return
    }

    Write-Host '  [3/3] Masaustu ve Baslat menusu kisayollari olusturuluyor...'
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
    Write-Host ''
    Write-Host "  Tamam! Program aciliyor. Sonraki seferlerde masaustundeki '$Title' simgesine tiklayin." -ForegroundColor Green
    Start-Process -FilePath $Exe -WorkingDirectory $Dest
}

Install-AlacakaranlikSponsor
