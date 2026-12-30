#!/bin/bash
set -e

# Ensure Homebrew and NVM/Node binaries are in PATH
NVM_NODE_BIN=""
if [ -d "$HOME/.nvm/versions/node" ]; then
    LATEST_NVM=$(ls -1 "$HOME/.nvm/versions/node" 2>/dev/null | tail -n 1)
    if [ -n "$LATEST_NVM" ]; then
        NVM_NODE_BIN="$HOME/.nvm/versions/node/$LATEST_NVM/bin:"
    fi
fi
export PATH="/opt/homebrew/bin:/usr/local/bin:${NVM_NODE_BIN}$PATH"

echo "Starting Local AI Clipper Development Servers..."

# Start FastAPI backend on port 8000
PYTHONPATH=. ./venv/bin/uvicorn apps.api.main:app --host 127.0.0.1 --port 8000 --reload &
BACKEND_PID=$!

# Start Next.js frontend on port 3000
cd apps/web
npm run dev -- -p 3000 &
FRONTEND_PID=$!
cd ../..

echo "Backend running on http://127.0.0.1:8000"
echo "Frontend running on http://localhost:3000"

cleanup() {
    echo "Stopping servers..."
    kill $BACKEND_PID 2>/dev/null || true
    kill $FRONTEND_PID 2>/dev/null || true
    exit 0
}

trap cleanup SIGINT SIGTERM

wait
