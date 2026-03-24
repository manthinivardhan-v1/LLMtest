#!/usr/bin/env bash
# scripts/start.sh — start the MCP server

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"

cd "$PROJECT_DIR"

# Activate venv if present
if [ -d ".venv" ]; then
    source .venv/bin/activate
fi

# Copy .env if missing
if [ ! -f ".env" ]; then
    cp .env.example .env
    echo "[!] .env created from .env.example — please fill in your credentials."
    exit 1
fi

echo "▶  Starting Offline Text-to-SQL MCP Server..."
echo "   API docs: http://localhost:8000/docs"
echo "   MCP tools: http://localhost:8000/mcp/tools"
echo ""

uvicorn app.main:app \
    --host 0.0.0.0 \
    --port 8000 \
    --reload \
    --log-level info
