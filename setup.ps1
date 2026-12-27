# MultiTool kurucusu (Windows). Kayitlar, indirmeler ve modeller korunur.
# Vekil sunucu gerekiyorsa once:  $env:HTTPS_PROXY = 'http://adres:port'
# Not: Windows PowerShell 5.1 uyumu icin bu dosyada yalnizca ASCII karakter kullanilir.
param([switch]$Reinstall, [switch]$NoBrowser, [switch]$Offline)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$Version = (Select-String -Path 'pyproject.toml' -Pattern '^version = "(.*)"').Matches[0].Groups[1].Value
$Imports = 'import fastapi, uvicorn, multipart, httpx, faster_whisper, yt_dlp'

# Eksik programlar winget ile kurulur (Windows 10/11'de hazir gelir).
function Install-Missing($Command, $Package) {
    if (Get-Command $Command -ErrorAction SilentlyContinue) { return }
    if ($Offline -or -not (Get-Command winget -ErrorAction SilentlyContinue)) { return }
    Write-Host "$Command kuruluyor (winget: $Package)..."
    & winget install --id $Package --exact --source winget --accept-source-agreements --accept-package-agreements | Out-Host
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User') + ';' + $env:Path
}
Install-Missing 'uv' 'astral-sh.uv'
Install-Missing 'ffmpeg' 'Gyan.FFmpeg'

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { throw 'uv eksik. https://docs.astral.sh/uv/getting-started/installation/ adresinden uv kurup tekrar deneyin.' }
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) { throw 'FFmpeg eksik. Windows icin FFmpeg kurup bin klasorunu PATH listesine ekleyin ve yeniden deneyin.' }

$Python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$Backup = $null

function Test-Runtime {
    $ErrorActionPreference = 'Continue'  # PS 5.1: yonlendirilen stderr hata sayilmasin
    if (-not (Test-Path $Python)) { return $false }
    & $Python -c $Imports 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}

try {
    if (Test-Path $Python) { & $Python launch.py --stop; if ($LASTEXITCODE -ne 0) { throw 'Eski uygulama durdurulamadi.' } }
    if ($Reinstall -and (Test-Path '.venv')) { $Backup = '.venv.rollback.' + [guid]::NewGuid().ToString('N'); Move-Item '.venv' $Backup }

    Write-Host "MultiTool $Version kuruluyor. Ders gecmisi, indirmeler ve modeller korunur."
    $Extra = @()
    if ($Offline) { $Extra += '--offline' }
    & uv sync --locked @Extra
    if ($LASTEXITCODE -ne 0) {
        # Kilit dosyasi yalnizca surum numarasi yuzunden eskimis olabilir ya da ag yoktur.
        Write-Warning 'uv.lock dogrulanamadi; kilitli surumlerle (--frozen) yeniden deneniyor.'
        & uv sync --frozen @Extra
    }
    if ($LASTEXITCODE -ne 0) {
        if (Test-Runtime) { Write-Warning 'Paketler guncellenemedi (internet/vekil?). Mevcut ortam yeterli; devam ediliyor.' }
        else { throw 'Python paketleri kurulamadi. Internet baglantisini (gerekirse HTTPS_PROXY) kontrol edin.' }
    }

    & $Python -c $Imports
    if ($LASTEXITCODE -ne 0) { throw 'Gerekli Python paketleri eksik.' }
    New-Item -ItemType Directory -Force '.install' | Out-Null
    $TestLog = Join-Path $PSScriptRoot '.install\tests.log'
    & { $ErrorActionPreference = 'Continue'; & $Python -m unittest discover -s tests *> $TestLog }
    if ($LASTEXITCODE -ne 0) { Write-Warning "Bazi testler basarisiz; kurulum suruyor. Ayrinti: $TestLog" }
    if ((Get-Command node -ErrorAction SilentlyContinue) -and (Test-Path 'browser-extension\tests')) {
        $Tests = @(Get-ChildItem 'browser-extension\tests\*.test.js' | ForEach-Object { $_.FullName })
        if ($Tests.Count -gt 0) {
            $Log = Join-Path $PSScriptRoot '.install\extension-tests.log'
            New-Item -ItemType Directory -Force (Split-Path $Log) | Out-Null
            & { $ErrorActionPreference = 'Continue'; & node --test @Tests *> $Log }
            if ($LASTEXITCODE -ne 0) { Write-Warning "Uzanti testleri basarisiz (istege bagli); ayrinti: $Log" }
        }
    }
    & $Python tools/install_native_host.py
    if ($LASTEXITCODE -ne 0) { throw 'Tarayici koprusu kurulamadi.' }

    $Wsh = New-Object -ComObject WScript.Shell
    $Shortcut = $Wsh.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'MultiTool.lnk'))
    $Shortcut.TargetPath = $Python
    $Shortcut.Arguments = '"' + (Join-Path $PSScriptRoot 'launch.py') + '"'
    $Shortcut.WorkingDirectory = $PSScriptRoot
    $Shortcut.IconLocation = Join-Path $PSScriptRoot 'assets\multitool.ico'
    $Shortcut.Description = 'MultiTool - indirme yoneticisi ve transkripsiyon'
    $Shortcut.Save()

    if ($NoBrowser) { & $Python launch.py --no-browser } else { & $Python launch.py }
    if ($LASTEXITCODE -ne 0) { throw 'MultiTool baslatilamadi.' }
    & $Python tools/cleanup_legacy.py --after-restart
    $Obsolete = $Backup; $Backup = $null
    if ($Obsolete) { Remove-Item $Obsolete -Recurse -Force -ErrorAction SilentlyContinue }
    Write-Host "MultiTool $Version kuruldu. Kayitlar, indirmeler ve modeller korundu."
} catch {
    if ($Backup) { if (Test-Path '.venv') { Remove-Item '.venv' -Recurse -Force }; Move-Item $Backup '.venv'; Write-Host 'Onceki Python ortami geri yuklendi.' }
    Write-Error $_
    exit 1
}
