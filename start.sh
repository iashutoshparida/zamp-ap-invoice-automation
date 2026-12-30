#!/usr/bin/env bash
set -e
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python tests/test_pipeline.py
echo "Starting VeriPay AP at http://localhost:8000 ..."
uvicorn app.main:app --reload --port 8000
