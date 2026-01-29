#!/bin/bash
# Load environment variables and run the oil price tracker

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Load .env file if it exists
if [ -f .env ]; then
    export $(grep -v '^#' .env | xargs)
fi

# Activate virtual environment if it exists
if [ -d venv ]; then
    source venv/bin/activate
fi

python3 oil_price_tracker.py "$@"
