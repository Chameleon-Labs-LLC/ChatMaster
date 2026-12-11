#!/usr/bin/env bash
# Discord Bot Setup Script for WSL/Linux
# Creates virtual environment, installs dependencies, and runs bot

set -e

echo "==================================="
echo "ChatMaster Bot (Headless) Setup"
echo "==================================="
echo ""

# Check Python version
echo "Checking Python version..."
if ! command -v python3 &> /dev/null; then
    echo "Error: Python 3 is not installed. Please install Python 3.10 or higher."
    exit 1
fi

PYTHON_VERSION=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
REQUIRED_VERSION="3.10"

if [ "$(printf '%s\n' "$REQUIRED_VERSION" "$PYTHON_VERSION" | sort -V | head -n1)" != "$REQUIRED_VERSION" ]; then
    echo "Error: Python $PYTHON_VERSION found, but Python 3.10+ is required."
    echo "Please install Python 3.10 or higher."
    exit 1
fi

echo "✓ Python $PYTHON_VERSION found"
echo ""

# Create virtual environment if it doesn't exist
if [ ! -d ".venv_linux" ]; then
    echo "Creating virtual environment..."
    python3 -m venv .venv_linux
    echo "✓ Virtual environment created"
else
    echo "✓ Virtual environment already exists"
fi

# Activate virtual environment
echo "Activating virtual environment..."
source .venv_linux/bin/activate
echo "✓ Virtual environment activated"
echo ""

# Upgrade pip and install dependencies
echo "Installing dependencies..."
pip install --upgrade pip --quiet
pip install -r requirements.txt --quiet
echo "✓ Dependencies installed"
echo ""

if [ ! -f "config.yaml" ]; then
    echo "⚠️  config.yaml not found. Copying config.example.yaml to config.yaml..."
    cp config.example.yaml config.yaml
    echo "Edit config.yaml and set discord.token, guild_id, and other options."
fi

# Run the bot headless with logging
echo "Starting ChatMaster headless..."
echo "Press Ctrl+C to stop the bot"
echo "==================================="
echo ""

# Create timestamped log file in Logs/
LOG_DIR="Logs"
mkdir -p "$LOG_DIR"
TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
LOG_FILE="$LOG_DIR/chatmaster_${TIMESTAMP}.log"
echo "Logging to $LOG_FILE"

# Stream to console and log file
python main.py --headless 2>&1 | tee -a "$LOG_FILE"
