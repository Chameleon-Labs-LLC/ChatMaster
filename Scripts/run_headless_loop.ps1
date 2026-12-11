# ChatMaster supervised runner for Windows PowerShell
# - Restarts the app when it exits with code 101
# - Sets CHATMASTER_SUPERVISED=1 so /admin_restart exits with 101

param(
  [switch]$GlobalScope
)

$ErrorActionPreference = "Stop"

$env:CHATMASTER_SUPERVISED = "1"
$restartCode = 101

$Host.UI.RawUI.WindowTitle = "ChatMaster Bot"
Write-Host "=== ChatMaster supervised runner (headless) ===" -ForegroundColor Cyan
Write-Host "Ctrl+C to stop supervising. Restart requests will be honored." -ForegroundColor Yellow

# Ensure venv is active if present
if (Test-Path ".venv\Scripts\Activate.ps1") {
  & .venv\Scripts\Activate.ps1
}

$python = "python"
$args = @("main.py","--headless")
if ($GlobalScope) { $args += @("--scope","global") }

do {
  Write-Host "Launching ChatMaster... (supervised mode)" -ForegroundColor Cyan
  $p = Start-Process -FilePath $python -ArgumentList $args -PassThru -NoNewWindow -WorkingDirectory (Get-Location)
  $p.WaitForExit()
  $code = $p.ExitCode
  Write-Host "ChatMaster exited with code $code" -ForegroundColor DarkGray
  if ($code -eq $restartCode) {
    Write-Host "Restart requested. Relaunching in 1s..." -ForegroundColor Yellow
    Start-Sleep -Seconds 1
  }
} while ($code -eq $restartCode)

exit $code
