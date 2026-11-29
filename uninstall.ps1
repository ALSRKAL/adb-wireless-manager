# ==============================================================================
#  ADB Wireless Manager - Windows uninstaller
#  Repo: https://github.com/ALSRKAL/adb-wireless-manager
#  Removes the tray shortcuts and stops the running tray. Settings, saved
#  devices and the phone itself are left untouched.
#  Run with:  powershell -ExecutionPolicy Bypass -File uninstall.ps1
# ==============================================================================
$ErrorActionPreference = 'Continue'

function Write-Ok($m)   { Write-Host "  [OK] $m" -ForegroundColor Green }
function Write-Warn2($m){ Write-Host "  [!] $m"  -ForegroundColor Yellow }

Write-Host "=== ADB Wireless Manager uninstaller (Windows) ==="

$startup = [Environment]::GetFolderPath('Startup')
$programs = [Environment]::GetFolderPath('Programs')
foreach ($path in @((Join-Path $startup 'ADB Wireless Tray.lnk'),
                    (Join-Path $programs 'ADB Wireless Manager.lnk'))) {
    if (Test-Path $path) {
        Remove-Item $path -Force -ErrorAction SilentlyContinue
        Write-Ok "Removed shortcut: $path"
    } else {
        Write-Warn2 "Shortcut not found: $path"
    }
}

# Stop the tray only when it is this app's pythonw process.
$stopped = 0
$procs = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" 2>$null
foreach ($p in $procs) {
    if ($p.CommandLine -and $p.CommandLine -match 'adbtray\.py') {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Ok "Stopped tray (pid $($p.ProcessId))"
        $stopped++
    }
}
if ($stopped -eq 0) { Write-Warn2 "No running tray found." }

Write-Host ""
Write-Ok "Done. Settings and saved devices were kept."
