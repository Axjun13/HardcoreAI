"""The desktop app's local SQLite database, end to end through the real API.

Runs in a subprocess so the engine is built for SQLite (HARDCOREAI_LOCAL_DB=1)
in a temporary data folder, whatever backend/.env says.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"

SCRIPT = r'''
import json, sys
from fastapi.testclient import TestClient
import main
H = {"Authorization": "Bearer TEST_TOKEN"}
out = {}
with TestClient(main.app) as c:
    from core.config import DATABASE_URL, IS_SQLITE
    out["sqlite"] = IS_SQLITE
    out["empty"] = c.get("/api/projects", headers=H).json()
    a = c.post("/api/projects", headers=H, json={"name": "Alpha", "description": "d", "board_id": "uno"})
    out["create"] = a.status_code
    pid = a.json()["id"]
    out["rename"] = c.patch(f"/api/projects/{pid}", headers=H, json={"name": "Alpha 2"}).json().get("name")
    out["conv_put"] = c.put(f"/api/projects/{pid}/conversation", headers=H, json={"history": [{"role": "user", "content": "hi"}]}).status_code
    out["conv_get"] = c.get(f"/api/projects/{pid}/conversation", headers=H).json()
    out["conv_bad"] = c.put(f"/api/projects/{pid}/conversation", headers=H, json={"history": "x"}).status_code
    out["traversal"] = c.put(f"/api/projects/{pid}/files/..%2F..%2Fescaped.txt", headers=H, json={"language": "text", "content": "x"}).status_code
    out["leading_slash"] = c.put(f"/api/projects/{pid}/files/%2Fsrc%2Fextra.cpp", headers=H, json={"language": "cpp", "content": "x"}).json().get("path")
    c.post("/api/projects", headers=H, json={"name": "Beta", "description": ""})
    out["limit"] = c.post("/api/projects", headers=H, json={"name": "Gamma", "description": ""}).status_code
    out["onboarding"] = c.put("/api/profile/onboarding", headers=H, json={"company_name": " X ", "phone_number": None, "role": "Student", "about": None, "primary_use_case": "Learning", "company_size": "Individual", "referral_source": "Other"}).json()["profile"]["company_name"]
    out["allowance"] = c.get("/api/profile/action-mode-allowance", headers=H).json()["remaining"]
    out["admin"] = c.get("/api/admin/dashboard", headers=H).status_code
    out["components"] = len(c.get("/api/components", headers=H).json())
    boards = c.get("/api/boards", headers=H).json()
    out["boards"] = len(boards)
    out["uno_status"] = next(b["support_status"] for b in boards if b["id"] == "uno")
    out["board_detail"] = c.get("/api/boards/bluepill_f103c8", headers=H).json()["compatibility"]["status"]
    out["delete"] = c.delete(f"/api/projects/{pid}", headers=H).status_code
    out["after_delete"] = [p["name"] for p in c.get("/api/projects", headers=H).json()]
# a second start on the same file keeps the data (upgrade-safe)
with TestClient(main.app) as c:
    out["restart"] = [p["name"] for p in c.get("/api/projects", headers=H).json()]
print("RESULT" + json.dumps(out))
'''


def test_local_database_round_trip(tmp_path):
    env = dict(os.environ)
    env.update({
        "HARDCOREAI_LOCAL_DB": "1",
        "HARDCOREAI_DATA_DIR": str(tmp_path / "data"),
        "HARDCOREAI_PROJECTS_DIR": str(tmp_path / "projects"),
        "ALLOW_TEST_TOKEN": "1",
    })
    proc = subprocess.run([sys.executable, "-c", SCRIPT], cwd=BACKEND, env=env,
                          capture_output=True, text=True, timeout=300)
    line = next((l for l in proc.stdout.splitlines() if l.startswith("RESULT")), None)
    assert line, proc.stdout[-2000:] + proc.stderr[-4000:]
    out = json.loads(line[len("RESULT"):])
    assert out["sqlite"] is True
    assert out["empty"] == []
    assert out["create"] == 200
    assert out["rename"] == "Alpha 2"
    assert out["conv_put"] == 200
    assert out["conv_get"] == {"history": [{"role": "user", "content": "hi"}]}
    assert out["conv_bad"] == 422
    assert out["traversal"] == 400
    assert out["leading_slash"] == "src/extra.cpp"
    assert out["limit"] == 403
    assert out["onboarding"] == "X"
    assert out["allowance"] == 500000
    assert out["admin"] == 404
    assert out["components"] > 50
    # a brand-new data folder still lists the whole bundled catalogue (it used
    # to be empty until a slow `pio boards` import ran)
    assert out["boards"] >= 1200
    assert out["uno_status"] == "full" and out["board_detail"] == "full"
    assert out["delete"] == 200
    assert out["after_delete"] == ["Beta"]
    assert out["restart"] == ["Beta"]
    assert (tmp_path / "data" / "hardcoreai.db").exists()
    assert (tmp_path / "projects" / "Beta").is_dir()
