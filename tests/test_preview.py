"""Tests for the page images behind the invoice preview."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from app import config
from app.main import app


def run_all_assertions() -> None:
    client = TestClient(app)
    for sample in client.get("/api/samples").json()["samples"]:
        res = client.get(f"/api/samples/{sample['filename']}/pages/1")
        assert res.status_code == 200 and res.content.startswith(b"\x89PNG"), sample["filename"]
        assert res.headers["X-Page-Count"] == "1"

    first = client.get("/api/samples").json()["samples"][0]["filename"]
    assert client.get(f"/api/samples/{first}/pages/2").status_code == 404
    assert client.get(f"/api/samples/{first}/pages/0").status_code == 404
    assert client.get("/api/samples/missing.pdf/pages/1").status_code == 404
    assert client.get("/api/samples/..%5C..%5CREADME.md/pages/1").status_code == 404

    broken = config.UPLOAD_DIR / "test_broken.pdf"
    broken.write_bytes(b"not a pdf")
    try:
        assert client.get("/api/uploads/test_broken.pdf/pages/1").status_code == 404
    finally:
        broken.unlink()

    print("ALL PREVIEW ASSERTIONS PASSED!")


if __name__ == "__main__":
    run_all_assertions()
