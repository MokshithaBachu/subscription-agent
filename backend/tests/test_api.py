"""API tests (TC01, TC02, isolation, security, end-to-end)."""
import io
import pathlib

import openpyxl
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)
SAMPLE = pathlib.Path(__file__).resolve().parents[2] / "sample_data"


def signup(email):
    r = client.post("/api/auth/register", json={"email": email, "password": "password123"})
    assert r.status_code == 201
    return {"Authorization": "Bearer " + r.json()["token"]}


def upload(h, name, data, kind="subscriptions"):
    return client.post("/api/uploads", headers=h, data={"kind": kind}, files={"file": (name, data)})


def test_auth_required():
    assert client.get("/api/subscriptions").status_code == 401
    assert client.get("/api/subscriptions", headers={"Authorization": "Bearer junk"}).status_code == 401


def test_tc01_csv_preview_and_full_flow():
    h = signup("a@example.com")
    r = upload(h, "s.csv", (SAMPLE / "sample_subscriptions.csv").read_bytes())
    assert r.status_code == 201
    fid = r.json()["file_id"]
    p = client.post(f"/api/uploads/{fid}/preview", headers=h).json()
    assert p["summary"]["total"] == 10 and p["summary"]["errors"] == 1
    bad = next(x for x in p["rows"] if x["status"] == "error")
    assert any(i["field"] == "currency" for i in bad["issues"])
    recs = [{"values": x["values"], "inferred": x["inferred"], "original": x["original"]} for x in p["rows"]]
    imp = client.post("/api/subscriptions/import", headers=h, json={"file_id": fid, "records": recs}).json()
    assert imp["imported"] == 9 and len(imp["rejected"]) == 1
    # usage file
    u = upload(h, "u.csv", (SAMPLE / "sample_usage.csv").read_bytes(), "usage").json()["file_id"]
    up = client.post(f"/api/uploads/{u}/preview", headers=h).json()
    ui = client.post("/api/subscriptions/import", headers=h, json={"file_id": u, "records": [{"values": x["values"]} for x in up["rows"]]}).json()
    assert ui["imported"] == 2
    run = client.post("/api/analysis/run", headers=h, json={"as_of": "2026-12-19"})
    assert run.status_code == 201
    res = run.json()
    assert set(res["totals"]) == {"INR", "USD"}
    top = res["recommendations"][0]
    assert top["service_name"] == "ShowTime Yearly" and top["renewal_flag"]
    assert res["overlaps"] and res["data_quality"]["status"] == "partial"
    # guide, export, history
    sid = top["subscription_id"]
    g = client.get(f"/api/subscriptions/{sid}/cancellation-guide", headers=h).json()
    assert g["guidance_type"] == "generic" and g["official_url"] is None
    assert client.get(f"/api/analysis/{res['analysis_id']}/export.csv", headers=h).text.startswith("priority_rank")
    assert len(client.get("/api/analysis", headers=h).json()) == 1
    # user action: keep
    client.post("/api/user-actions", headers=h, json={"subscription_id": sid, "choice": "keep"})
    again = client.post("/api/analysis/run", headers=h, json={"as_of": "2026-12-19"}).json()
    assert next(r for r in again["recommendations"] if r["subscription_id"] == sid)["type"] == "keep"


def test_tc02_xlsx_upload_and_template_roundtrip():
    h = signup("b@example.com")
    t = client.get("/api/template.xlsx")
    assert t.status_code == 200
    fid = upload(h, "t.xlsx", t.content).json()["file_id"]
    p = client.post(f"/api/uploads/{fid}/preview", headers=h).json()
    assert p["summary"]["total"] == 2 and p["summary"]["errors"] == 0


def test_user_isolation():
    a, b = signup("iso1@example.com"), signup("iso2@example.com")
    fid = upload(a, "s.csv", b"service_name,amount,currency,billing_cycle\nX,10,INR,monthly\n").json()["file_id"]
    assert client.post(f"/api/uploads/{fid}/preview", headers=b).status_code == 404
    assert client.delete(f"/api/uploads/{fid}", headers=b).status_code == 404
    p = client.post(f"/api/uploads/{fid}/preview", headers=a).json()
    client.post("/api/subscriptions/import", headers=a, json={"file_id": fid, "records": [{"values": p["rows"][0]["values"]}]})
    sid = client.get("/api/subscriptions", headers=a).json()[0]["subscription_id"]
    assert client.get("/api/subscriptions", headers=b).json() == []
    assert client.put(f"/api/subscriptions/{sid}", headers=b, json={"notes": "x"}).status_code == 404
    assert client.delete(f"/api/subscriptions/{sid}", headers=b).status_code == 404
    assert client.get(f"/api/subscriptions/{sid}/cancellation-guide", headers=b).status_code == 404


def test_upload_validation():
    h = signup("c@example.com")
    assert upload(h, "x.exe", b"abc").status_code == 400
    assert upload(h, "x.csv", b"   ").status_code == 400
    assert upload(h, "x.xlsx", b"not a zip").status_code == 400
    assert upload(h, "big.csv", b"a" * (2 * 1024 * 1024 + 10)).status_code == 413
    fid = upload(h, "m.csv", b"foo,bar\n1,2\n").json()["file_id"]
    r = client.post(f"/api/uploads/{fid}/preview", headers=h)
    assert r.status_code == 400 and "Missing required column" in r.json()["detail"]


def test_edit_validates_and_marks_user_entered():
    h = signup("d@example.com")
    fid = upload(h, "s.csv", b"service_name,amount,currency,billing_cycle\nX,10,INR,monthly\n").json()["file_id"]
    p = client.post(f"/api/uploads/{fid}/preview", headers=h).json()
    client.post("/api/subscriptions/import", headers=h, json={"file_id": fid, "records": [{"values": p["rows"][0]["values"]}]})
    sid = client.get("/api/subscriptions", headers=h).json()[0]["subscription_id"]
    assert client.put(f"/api/subscriptions/{sid}", headers=h, json={"amount": "abc"}).status_code == 422
    assert client.put(f"/api/subscriptions/{sid}", headers=h, json={"amount": "120", "billing_cycle": "yearly"}).status_code == 200
    s = client.get("/api/subscriptions", headers=h).json()[0]
    assert s["data_source"] == "user_entered" and s["monthly_cost"] == 10.0


def test_csv_export_neutralises_formulas_and_delete_data():
    h = signup("e@example.com")
    fid = upload(h, "s.csv", b"service_name,amount,currency,billing_cycle\n=cmd|' /C calc'!A0,10,INR,monthly\n").json()["file_id"]
    p = client.post(f"/api/uploads/{fid}/preview", headers=h).json()
    client.post("/api/subscriptions/import", headers=h, json={"file_id": fid, "records": [{"values": p["rows"][0]["values"]}]})
    aid = client.post("/api/analysis/run", headers=h, json={}).json()["analysis_id"]
    assert "'=cmd" in client.get(f"/api/analysis/{aid}/export.csv", headers=h).text
    assert client.delete("/api/data", headers=h).status_code == 204
    assert client.get("/api/subscriptions", headers=h).json() == []


def test_admin_requires_configuration():
    h = signup("f@example.com")
    assert client.get("/api/admin/metrics", headers=h).status_code == 403
