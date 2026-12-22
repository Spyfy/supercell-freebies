# Supercell Freebies - install, update and cleanup (one script for everything)
#
# First install: download and extract the release ZIP, then run in PowerShell:
#   powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\Downloads\supercell-freebies\setup.ps1"
# Update: extract the new release ZIP (or put the new files into your Downloads folder) and run setup.ps1 again.

$ErrorActionPreference = "Continue"
$ziel      = "C:\SupercellFreebies"
$downloads = (New-Object -ComObject Shell.Application).NameSpace('shell:Downloads').Self.Path
$aufgabe   = "Supercell Freebies"
$dashAufg  = "Supercell Freebies Dashboard"
$dateien   = @("freebies.py", "dashboard.py", "lang.json", "setup.ps1")

function Schritt($text) { Write-Host ""; Write-Host "== $text" -ForegroundColor Cyan }
function Groesse($pfad) {
    if (-not (Test-Path $pfad)) { return 0 }
    return (Get-ChildItem $pfad -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
}

Schritt "Checking requirements"
# Find Python. Several versions may be installed (e.g. a very new one without Playwright packages yet), so:
# 1. a Python that already has Playwright, 2. otherwise the first one where Playwright can be installed.
$kandidaten = @()
try { $kandidaten += (& py -0p 2>$null) | ForEach-Object { if ($_ -match '([A-Za-z]:\\.+?python\.exe)') { $Matches[1] } } } catch {}
$kandidaten += Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe", "$env:ProgramFiles\Python3*\python.exe" -ErrorAction SilentlyContinue |
    Sort-Object FullName -Descending | ForEach-Object { $_.FullName }
try { $kandidaten += (Get-Command python -All -ErrorAction SilentlyContinue | Where-Object { $_.Source -notlike "*WindowsApps*" }).Source } catch {}
$kandidaten = @($kandidaten | Where-Object { $_ -and (Test-Path $_) } | Select-Object -Unique)
$py = $null
foreach ($k in $kandidaten) { & $k -c "import playwright" 2>$null; if ($LASTEXITCODE -eq 0) { $py = $k; break } }
if (-not $py) {
    foreach ($k in $kandidaten) {
        Write-Host "Installing Playwright for $k ..."
        & $k -m pip install --quiet --disable-pip-version-check playwright
        if ($LASTEXITCODE -eq 0) { $py = $k; break }
    }
}
if (-not $py) {
    Write-Host "No usable Python found. Please install Python 3.13 (https://www.python.org/downloads/ or 'winget install Python.Python.3.13')." -ForegroundColor Red
    if ($kandidaten) { Write-Host ("Tried: " + ($kandidaten -join ", ")) }
    exit 1
}
$pyw = Join-Path (Split-Path $py) "pythonw.exe"
if (-not (Test-Path $pyw)) { $pyw = $py }
Write-Host "Python: $py"
$chrome = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe", "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
            "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $chrome) { Write-Host "Google Chrome not found. Please install Chrome (it is used to open the store)." -ForegroundColor Red; exit 1 }
Write-Host "Chrome: $chrome"
New-Item -ItemType Directory -Path $ziel -Force | Out-Null
$vorher = Groesse $ziel

Schritt "Stopping running processes"
Get-CimInstance Win32_Process -Filter "name='pythonw.exe' OR name='python.exe' OR name='chrome.exe'" |
    Where-Object { $_.CommandLine -like "*$ziel\*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 2
Write-Host "OK"

Schritt "Copying program files"
# Source: the folder of this script (extracted release) or new files in the Downloads folder
$quellen = @()
if ($PSScriptRoot -and ((Resolve-Path $PSScriptRoot).Path -ne (Resolve-Path $ziel).Path)) { $quellen += $PSScriptRoot }
$quellen += $downloads
foreach ($datei in $dateien) {
    foreach ($ordner in $quellen) {
        $quelle = Join-Path $ordner $datei
        if (Test-Path $quelle) {
            if ($ordner -eq $downloads) { Move-Item $quelle (Join-Path $ziel $datei) -Force }
            else { Copy-Item $quelle (Join-Path $ziel $datei) -Force }
            Write-Host "Copied: $datei"
            break
        }
    }
}
foreach ($datei in @("freebies.py", "dashboard.py", "lang.json")) {
    if (-not (Test-Path (Join-Path $ziel $datei))) { Write-Host "MISSING: $datei" -ForegroundColor Red; exit 1 }
}
Get-ChildItem $ziel -Filter "__pycache__" -Directory -Recurse -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force

Schritt "Checking Python package (Playwright, uses your installed Chrome)"
& $py -m pip install --quiet --disable-pip-version-check --upgrade playwright
& $py -m pip cache purge 2>$null | Out-Null
Write-Host "OK ($py)"

Schritt "Task '$aufgabe' (daily shortly after the store reset + 3 min after sign-in)"
$aktion = New-ScheduledTaskAction -Execute $pyw -Argument "`"$ziel\freebies.py`"" -WorkingDirectory $ziel
$t1 = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; $t1.Delay = "PT3M"
# The store resets at 08:00 UTC; convert to this PC's time zone
$reset = [DateTime]::SpecifyKind([DateTime]::UtcNow.Date.AddHours(8), [DateTimeKind]::Utc).ToLocalTime().AddMinutes(5)
$t2 = New-ScheduledTaskTrigger -Daily -At $reset
$set = New-ScheduledTaskSettingsSet -Priority 7 -StartWhenAvailable -MultipleInstances IgnoreNew `
       -ExecutionTimeLimit (New-TimeSpan -Hours 3) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $aufgabe -Action $aktion -Trigger $t1,$t2 -Settings $set -Force | Out-Null
Write-Host "OK (daily at $($reset.ToString('HH:mm')))"

Schritt "Task '$dashAufg' (dashboard in the background)"
$aktion = New-ScheduledTaskAction -Execute $pyw -Argument "`"$ziel\dashboard.py`" --dauerhaft" -WorkingDirectory $ziel
$t1 = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$set = New-ScheduledTaskSettingsSet -Priority 7 -StartWhenAvailable -MultipleInstances IgnoreNew `
       -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $dashAufg -Action $aktion -Trigger $t1 -Settings $set -Force | Out-Null
Write-Host "OK"

Schritt "Cleaning up data (account IDs, unused images, old backups, shorter log)"
& $py "$ziel\freebies.py" --aufraeumen

Schritt "Starting dashboard"
Start-ScheduledTask -TaskName $dashAufg
Start-Sleep -Seconds 2

$nachher = Groesse $ziel
Write-Host ""
Write-Host ("$ziel : {0:N1} MB -> {1:N1} MB" -f ($vorher/1MB), ($nachher/1MB))
Write-Host "Dashboard: http://127.0.0.1:8765" -ForegroundColor Green
Write-Host "Done." -ForegroundColor Green
