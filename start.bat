@echo off
python -m venv .venv
call .venv\Scriptsctivate
pip install -r requirements.txt
python tests	est_pipeline.py
echo Starting VeriPay AP at http://localhost:8000 ...
uvicorn app.main:app --reload --port 8000
