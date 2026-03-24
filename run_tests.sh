#!/usr/bin/env bash
# scripts/run_tests.sh — run the full test suite

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"

cd "$PROJECT_DIR"

if [ -d ".venv" ]; then
    source .venv/bin/activate
fi

echo "▶  Installing dependencies..."
pip install -q -r requirements.txt

echo ""
echo "▶  Running tests..."
echo ""

pytest tests/ -v --tb=short "$@"
