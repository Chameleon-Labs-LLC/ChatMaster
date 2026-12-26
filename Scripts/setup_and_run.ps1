# Discord Bot Setup Script for PowerShell
# Creates virtual environment, installs dependencies, and runs bot

$ErrorActionPreference = "Stop"

Write-Host "===================================" -ForegroundColor Cyan
Write-Host "ChatMaster Bot (Headless) Setup" -ForegroundColor Cyan
Write-Host "===================================" -ForegroundColor Cyan
Write-Host ""

# Check Python version
Write-Host "Checking Python version..." -ForegroundColor Yellow

try {
    $pythonVersion = python --version 2>&1
    if ($pythonVersion -match "Python (\d+)\.(\d+)") {
        $major = [int]$matches[1]
        $minor = [int]$matches[2]

        if ($major -lt 3 -or ($major -eq 3 -and $minor -lt 12)) {
            Write-Host "Error: Python $major.$minor found, but Python 3.12+ is required." -ForegroundColor Red
            Write-Host "Please install Python 3.12 or higher from python.org" -ForegroundColor Red
            exit 1
        }

        Write-Host "✓ Python $major.$minor found" -ForegroundColor Green
    }
} catch {
    Write-Host "Error: Python is not installed or not in PATH." -ForegroundColor Red
    Write-Host "Please install Python 3.12+ from https://python.org" -ForegroundColor Red
    exit 1
}

Write-Host ""

# Create virtual environment if it doesn't exist
if (-not (Test-Path ".venv")) {
    Write-Host "Creating virtual environment..." -ForegroundColor Yellow
    python -m venv .venv
    Write-Host "✓ Virtual environment created" -ForegroundColor Green
} else {
    Write-Host "✓ Virtual environment already exists" -ForegroundColor Green
}

# Activate virtual environment
Write-Host "Activating virtual environment..." -ForegroundColor Yellow
& .venv\Scripts\Activate.ps1
Write-Host "✓ Virtual environment activated" -ForegroundColor Green
Write-Host ""

# Upgrade pip and install dependencies
Write-Host "Installing dependencies..." -ForegroundColor Yellow
pip install --upgrade pip --quiet
pip install -r requirements.txt --quiet
if ($LASTEXITCODE -ne 0) {
    # requirements.txt is a hashed lock (#134): pip refuses any file whose
    # hash does not match. Do not start the bot from a half-installed venv.
    Write-Host "Error: installing dependencies failed (see the pip output above)." -ForegroundColor Red
    exit 1
}
Write-Host "✓ Dependencies installed" -ForegroundColor Green
Write-Host ""

if (-not (Test-Path "config.yaml")) {
    Write-Host "⚠️  config.yaml not found. Copying example..." -ForegroundColor Yellow
    Copy-Item -Force config.example.yaml config.yaml
    Write-Host "Edit config.yaml and set discord.token, guild_id, and other options." -ForegroundColor Yellow
}

# Run the bot headless with logging
Write-Host "Starting ChatMaster headless..." -ForegroundColor Cyan
Write-Host "Press Ctrl+C to stop the bot" -ForegroundColor Yellow
Write-Host "===================================" -ForegroundColor Cyan
Write-Host ""

# Create timestamped log file in Logs/
$logDir = Join-Path (Get-Location) "Logs"
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Force -Path $logDir | Out-Null }
$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$logFile = Join-Path $logDir "chatmaster_$timestamp.log"
Write-Host "Logging to $logFile" -ForegroundColor Green

# Stream to console and log file
python main.py --headless 2>&1 | Tee-Object -FilePath $logFile -Append
