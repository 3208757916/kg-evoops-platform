from pathlib import Path
import os, sys, tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ["KG_EVOOPS_DB"] = str(Path(tempfile.gettempdir()) / "kg_evoops_smoke.sqlite3")
try:
    Path(os.environ["KG_EVOOPS_DB"]).unlink()
except FileNotFoundError:
    pass

from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)

def main():
    r = client.post("/api/auth/login", json={"username":"admin","password":"admin123"})
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    h = {"Authorization": "Bearer " + token}

    r = client.post("/api/workspaces", json={"name":"Smoke KG","description":"test"}, headers=h)
    assert r.status_code == 200, r.text
    wid = r.json()["id"]

    root = ROOT / "samples"
    files = {
        "entities": ("entities.csv", (root/"entities.csv").read_bytes(), "text/csv"),
        "relations": ("relations.csv", (root/"relations.csv").read_bytes(), "text/csv"),
        "descriptions": ("descriptions.csv", (root/"descriptions.csv").read_bytes(), "text/csv"),
    }
    r = client.post(f"/api/workspaces/{wid}/kg/import-old", files=files, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["entities"] >= 5

    text = "过氧化氢在二氧化锰催化下分解生成水和氧气。二氧化锰是一种催化剂。氧气可以用带火星的木条检验。试管用于盛放过氧化氢溶液。"
    r = client.post(f"/api/workspaces/{wid}/sources/text", json={"title":"new text","content":text,"reliability":0.9}, headers=h)
    assert r.status_code == 200, r.text
    sid = r.json()["source_id"]

    r = client.post(f"/api/workspaces/{wid}/sources/{sid}/pipeline", headers=h)
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["claims"] > 0
    assert result["patches"] > 0

    patches = client.get(f"/api/workspaces/{wid}/patches", headers=h).json()["items"]
    pending = [p["id"] for p in patches if p["status"] == "pending"]
    assert pending

    r = client.post(f"/api/workspaces/{wid}/patches/apply", json={"ids": pending[:3]}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["applied"]

    r = client.get(f"/api/workspaces/{wid}/quality", headers=h)
    assert r.status_code == 200, r.text
    q = r.json()["metrics"]
    assert q["entity_count"] >= 5

    r = client.get(f"/api/workspaces/{wid}/graph?view=diff", headers=h)
    assert r.status_code == 200
    g = r.json()
    assert "nodes" in g and "edges" in g

    versions = client.get(f"/api/workspaces/{wid}/versions", headers=h).json()["items"]
    assert versions

    # export
    r = client.get(f"/api/workspaces/{wid}/export/quality_report.md", headers=h)
    assert r.status_code == 200
    assert "图谱质量报告" in r.text

    print("SMOKE_TEST_OK")
    print("claims", result["claims"], "patches", result["patches"], "entities", q["entity_count"], "relations", q["relation_count"])

if __name__ == "__main__":
    main()
