"""Tests for adding, deactivating, and matching approved vendors through the API."""

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from app import database
from app.main import app
from app.matching import match_vendor


def run_all_assertions() -> None:
    original_db = database.DB_PATH
    with tempfile.TemporaryDirectory() as tmp:
        database.DB_PATH = Path(tmp) / "test.db"
        try:
            with TestClient(app) as client:
                assert not match_vendor("EXAMPLE AIRWAYS LIMITED").matched

                res = client.post("/api/vendors", json={"name": "  Example  Airways Limited "})
                assert res.status_code == 201, res.text
                vendor = res.json()
                assert (vendor["vendor_id"], vendor["name"], vendor["status"]) == ("V-1006", "Example Airways Limited", "ACTIVE")
                assert match_vendor("EXAMPLE AIRWAYS LIMITED").vendor_id == "V-1006"

                assert client.post("/api/vendors", json={"name": "example airways ltd"}).status_code == 409
                assert client.post("/api/vendors", json={"name": "  "}).status_code == 400

                url = "/api/vendors/V-1006/status"
                assert client.post(url, json={"status": "INACTIVE"}).json()["status"] == "INACTIVE"
                assert match_vendor("Example Airways Limited").status == "INACTIVE"
                assert client.post(url, json={"status": "MAYBE"}).status_code == 400
                assert client.post("/api/vendors/V-9999/status", json={"status": "ACTIVE"}).status_code == 404

                # Resetting the demo restores the original vendors and keeps added ones.
                client.post("/api/vendors/V-1001/status", json={"status": "INACTIVE"})
                client.post("/api/reset-demo")
                vendors = {v["vendor_id"]: v["status"] for v in client.get("/api/master-data").json()["vendors"]}
                assert len(vendors) == 6 and vendors["V-1001"] == "ACTIVE" and vendors["V-1006"] == "INACTIVE"
        finally:
            database.DB_PATH = original_db

    print("ALL VENDOR MANAGEMENT ASSERTIONS PASSED!")


if __name__ == "__main__":
    run_all_assertions()
