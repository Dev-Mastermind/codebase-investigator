#!/bin/bash
set -e

if [ ! -f .env ]; then
  echo "No .env file found. Copy .env.example and add your ANTHROPIC_API_KEY."
  exit 1
fi

source .env

if [ -z "$ANTHROPIC_API_KEY" ]; then
  echo "ANTHROPIC_API_KEY is not set in .env"
  exit 1
fi

# Create venv if needed (prefer Python 3.12 — 3.14 lacks pydantic-core wheels)
if [ ! -d "venv" ]; then
  echo "Creating virtual environment..."
  PYTHON=$(command -v python3.12 || command -v python3.11 || command -v python3.10 || command -v python3)
  echo "Using $PYTHON"
  "$PYTHON" -m venv venv
fi

source venv/bin/activate

echo "Installing dependencies..."
pip install -q -r requirements.txt

echo "Starting server at http://localhost:8000"
uvicorn backend.main:app --host 0.0.0.0 --port 8000 --reload
