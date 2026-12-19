"""FastAPI application: REST API + static frontend."""
import csv
import datetime as dt
import io
import json
import os
import pathlib
import re
import uuid
from typing import Any, Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Response, UploadFile
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, db, guides, ingestion, repo
from .analysis import DEFAULT_SETTINGS, annual_cost, is_stale, monthly_cost
from .recommend import run_analysis

app = FastAPI(title="Subscription Cancellation Decision Agent", version="1.0")
db.init()
FRONTEND = pathlib.Path(__file__).resolve().parents[2] / "frontend"
SAMPLE = pathlib.Path(__file__).resolve().parents[2] / "sample_data"


# ---------- auth ----------
def current_user(authorization: str = Header(default="")):
    if not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Sign in to continue.")
    uid = auth.read_token(authorization[7:].strip())
    user = repo.user_by_id(uid) if uid else None
    if not user:
        raise HTTPException(401, "Your session has expired. Sign in again.")
    return user


class Credentials(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=200)
    password: str = Field(min_length=8, max_length=200)


@app.post("/api/auth/register", status_code=201)
def register(c: Credentials):
    email = c.email.lower()
    if repo.user_by_email(email):
        raise HTTPException(409, "An account with this email already exists.")
    uid = repo.create_user(email, auth.hash_password(c.password))
    return {"token": auth.make_token(uid), "email": email}


@app.post("/api/auth/login")
def login(c: Credentials):
    u = repo.user_by_email(c.email.lower())
    if not u or not auth.verify_password(c.password, u["pw_hash"]):
        raise HTTPException(401, "Email or password is incorrect.")
    return {"token": auth.make_token(u["user_id"]), "email": u["email"]}


@app.get("/api/me")
def me(user=Depends(current_user)):
    return {"email": user["email"], "user_id": user["user_id"]}


# ---------- templates ----------
TEMPLATE_HEADERS = ingestion.SUB_FIELDS
TEMPLATE_ROWS = [
    ["StreamPlus", "Streaming", "Premium", "499", "INR", "monthly", "2027-01-05", "3", "days", "30 days", "Movies and series", ""],
    ["CloudBox", "Cloud Storage", "100 GB", "1299", "INR", "yearly", "2027-02-12", "12", "GB used", "30 days", "File backup", ""],
]
TEMPLATE_COLS = ["service_name", "category", "plan_name", "amount", "currency", "billing_cycle", "next_renewal_date",
                 "usage_frequency", "usage_units", "usage_period", "purpose", "notes"]


@app.get("/api/template.csv")
def template_csv():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(TEMPLATE_COLS)
    w.writerows(TEMPLATE_ROWS)
    return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=subscriptions_template.csv"})


@app.get("/api/template.xlsx")
def template_xlsx():
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "subscriptions"
    ws.append(TEMPLATE_COLS)
    for r in TEMPLATE_ROWS:
        ws.append(r)
    b = io.BytesIO()
    wb.save(b)
    return Response(b.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": "attachment; filename=subscriptions_template.xlsx"})


# ---------- uploads ----------
@app.post("/api/uploads", status_code=201)
async def upload(file: UploadFile = File(...), kind: str = Form("subscriptions"), user=Depends(current_user)):
    if kind not in ("subscriptions", "usage"):
        raise HTTPException(400, "kind must be 'subscriptions' or 'usage'.")
    name = pathlib.Path(file.filename or "").name
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in ("csv", "xlsx"):
        raise HTTPException(400, f"Unsupported file type '.{ext}'. Upload a .csv or .xlsx file.")
    data = await file.read(ingestion.MAX_BYTES + 1)
    if len(data) > ingestion.MAX_BYTES:
        raise HTTPException(413, "The file is larger than 2 MB. Split it into smaller files.")
    if not data.strip():
        raise HTTPException(400, "The file is empty.")
    if (ext == "xlsx" and not data.startswith(b"PK")) or (ext == "csv" and b"\x00" in data):
        raise HTTPException(400, f"The content does not look like a valid .{ext} file.")
    folder = db.data_dir() / "uploads" / str(user["user_id"])
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{uuid.uuid4().hex}.{ext}"
    path.write_bytes(data)
    fid = repo.add_upload(user["user_id"], name[:200], ext, kind, path)
    return {"file_id": fid, "filename": name, "kind": kind, "processing_status": "uploaded"}


@app.get("/api/uploads")
def uploads(user=Depends(current_user)):
    return repo.list_uploads(user["user_id"])


@app.post("/api/uploads/{file_id}/preview")
def preview(file_id: int, user=Depends(current_user)):
    up = repo.get_upload(user["user_id"], file_id)
    if not up or not up["stored_path"] or not os.path.exists(up["stored_path"]):
        raise HTTPException(404, "Upload not found. It may have been deleted.")
    try:
        keys = repo.existing_keys(user["user_id"]) if up["kind"] == "subscriptions" else frozenset()
        result = ingestion.build_preview(up["stored_path"], up["file_type"], up["kind"], keys)
    except ingestion.IngestError as e:
        repo.set_upload_status(user["user_id"], file_id, "failed")
        raise HTTPException(400, str(e))
    repo.set_upload_status(user["user_id"], file_id, "previewed")
    return {"file_id": file_id, "filename": up["filename"], **result}


class ImportRecord(BaseModel):
    values: dict[str, Any]
    inferred: list[str] = []
    original: Optional[dict[str, Any]] = None


class ImportIn(BaseModel):
    file_id: int
    records: list[ImportRecord] = Field(max_length=ingestion.MAX_ROWS)


@app.post("/api/subscriptions/import")
def import_records(body: ImportIn, user=Depends(current_user)):
    uid = user["user_id"]
    up = repo.get_upload(uid, body.file_id)
    if not up:
        raise HTTPException(404, "Upload not found.")
    imported, rejected, unmatched = 0, [], []
    for i, rec in enumerate(body.records):
        if up["kind"] == "subscriptions":
            clean, issues, _ = ingestion.validate_row(rec.values)
            if not clean:
                rejected.append({"index": i, "issues": issues})
                continue
            repo.insert_subscription(uid, clean, body.file_id, rec.original or rec.values, rec.inferred, up["filename"])
            imported += 1
        else:
            clean, issues, _ = ingestion.validate_usage_row(rec.values)
            if not clean:
                rejected.append({"index": i, "issues": issues})
                continue
            match = repo.find_subs_by_name(uid, clean["service_name"])
            if not match:
                unmatched.append(clean["service_name"])
                continue
            repo.insert_usage(uid, match[0]["subscription_id"], clean, up["filename"])
            imported += 1
    if imported:
        repo.set_upload_status(uid, body.file_id, "imported")
    return {"imported": imported, "rejected": rejected, "unmatched_services": sorted(set(unmatched))}


@app.delete("/api/uploads/{file_id}", status_code=204)
def delete_upload(file_id: int, delete_records: bool = False, user=Depends(current_user)):
    up = repo.get_upload(user["user_id"], file_id)
    if not up:
        raise HTTPException(404, "Upload not found.")
    try:
        os.remove(up["stored_path"])
    except OSError:
        pass
    repo.delete_upload(user["user_id"], file_id, delete_records)
    return Response(status_code=204)


# ---------- subscriptions ----------
def _public(s, settings):
    today = dt.date.today()
    return {**{k: s[k] for k in ("subscription_id", "service_name", "category", "plan_name", "amount", "currency",
                                 "billing_cycle", "renewal_date", "start_date", "purpose", "notes", "status",
                                 "user_decision", "remind_until", "overlap_status", "data_source", "provenance",
                                 "imported_at", "updated_at")},
            "monthly_cost": round(monthly_cost(s["amount"], s["billing_cycle"]), 2),
            "annual_cost": round(annual_cost(s["amount"], s["billing_cycle"]), 2),
            "cost_is_estimate": s["billing_cycle"] == "weekly", "stale": is_stale(s, today, settings),
            "usage": s.get("usage")}


@app.get("/api/subscriptions")
def list_subscriptions(user=Depends(current_user)):
    st = repo.get_settings(user["user_id"])
    return [_public(s, st) for s in repo.subs_with_usage(user["user_id"], include_cancelled=True)]


class SubscriptionUpdate(BaseModel):
    service_name: Optional[str] = None
    category: Optional[str] = None
    plan_name: Optional[str] = None
    amount: Optional[str] = None
    currency: Optional[str] = None
    billing_cycle: Optional[str] = None
    next_renewal_date: Optional[str] = None
    start_date: Optional[str] = None
    purpose: Optional[str] = None
    notes: Optional[str] = None
    usage_frequency: Optional[str] = None
    usage_units: Optional[str] = None
    usage_period: Optional[str] = None


@app.put("/api/subscriptions/{sid}")
def update_subscription(sid: int, body: SubscriptionUpdate, user=Depends(current_user)):
    uid = user["user_id"]
    s = repo.get_sub(uid, sid)
    if not s:
        raise HTTPException(404, "Subscription not found.")
    changes = {k: v for k, v in body.model_dump().items() if v is not None}
    raw = {"service_name": s["service_name"], "category": s["category"] or "", "plan_name": s["plan_name"] or "",
           "amount": str(s["amount"]), "currency": s["currency"], "billing_cycle": s["billing_cycle"],
           "next_renewal_date": s["renewal_date"] or "", "start_date": s["start_date"] or "",
           "purpose": s["purpose"] or "", "notes": s["notes"] or "", **changes}
    clean, issues, _ = ingestion.validate_row(raw)
    if not clean:
        raise HTTPException(422, detail={"message": "Some values are invalid.", "issues": issues})
    edited = sorted(set(s["provenance"].get("user_edited", [])) | set(changes))
    repo.update_sub(uid, sid, {
        "service_name": clean["service_name"], "category": clean["category"], "plan_name": clean["plan_name"],
        "amount": clean["amount"], "currency": clean["currency"], "billing_cycle": clean["billing_cycle"],
        "renewal_date": clean["renewal_date"], "start_date": clean["start_date"], "purpose": clean["purpose"],
        "notes": clean["notes"], "data_source": "user_entered",
        "provenance": json.dumps({**s["provenance"], "user_edited": edited})})
    if any(k.startswith("usage_") for k in changes):
        c2, _, _ = ingestion.validate_row({**raw, "usage_frequency": changes.get("usage_frequency", ""),
                                           "usage_units": changes.get("usage_units", ""),
                                           "usage_period": changes.get("usage_period", "")})
        if c2 and c2["usage"]:
            u = c2["usage"]
            repo.insert_usage(uid, sid, {"period_start": None, "period_end": None, "period_days": u["period_days"],
                                         "metric_name": "usage", "metric_value": u["value"], "metric_unit": u["unit"]}, "entered by you")
    return {"updated": True, "warnings": issues}


@app.delete("/api/subscriptions/{sid}", status_code=204)
def delete_subscription(sid: int, user=Depends(current_user)):
    if not repo.delete_sub(user["user_id"], sid):
        raise HTTPException(404, "Subscription not found.")
    return Response(status_code=204)


class OverlapIn(BaseModel):
    subscription_ids: list[int] = Field(min_length=1, max_length=50)
    status: str = Field(pattern="^(confirmed|dismissed|clear)$")


@app.post("/api/overlap")
def set_overlap(body: OverlapIn, user=Depends(current_user)):
    for sid in body.subscription_ids:
        if repo.get_sub(user["user_id"], sid):
            repo.update_sub(user["user_id"], sid, {"overlap_status": None if body.status == "clear" else body.status})
    return {"updated": True}


class ActionIn(BaseModel):
    subscription_id: int
    choice: str = Field(pattern="^(keep|cancelled|remind_later|clear)$")
    remind_days: int = Field(default=7, ge=1, le=365)
    recommendation_id: Optional[int] = None


@app.post("/api/user-actions")
def user_action(body: ActionIn, user=Depends(current_user)):
    uid = user["user_id"]
    if not repo.get_sub(uid, body.subscription_id):
        raise HTTPException(404, "Subscription not found.")
    f = {"keep": {"user_decision": "keep", "status": "active", "remind_until": None},
         "cancelled": {"user_decision": "cancelled", "status": "cancelled", "remind_until": None},
         "remind_later": {"user_decision": "remind_later", "status": "active",
                          "remind_until": (dt.date.today() + dt.timedelta(days=body.remind_days)).isoformat()},
         "clear": {"user_decision": None, "status": "active", "remind_until": None}}[body.choice]
    repo.update_sub(uid, body.subscription_id, f)
    repo.record_action(uid, body.subscription_id, body.recommendation_id, body.choice, "recorded (entered by you)")
    return {"recorded": True, "note": "Status is entered by you and is not verified with the provider."}


# ---------- settings ----------
class SettingsIn(BaseModel):
    low_usage_active_day_ratio: float = Field(DEFAULT_SETTINGS["low_usage_active_day_ratio"], gt=0, le=1)
    low_usage_min_sessions_30d: float = Field(DEFAULT_SETTINGS["low_usage_min_sessions_30d"], ge=0, le=1000)
    low_usage_min_hours_30d: float = Field(DEFAULT_SETTINGS["low_usage_min_hours_30d"], ge=0, le=1000)
    high_cost_monthly: float = Field(DEFAULT_SETTINGS["high_cost_monthly"], gt=0)
    reminder_days: int = Field(DEFAULT_SETTINGS["reminder_days"], ge=1, le=90)
    stale_days: int = Field(DEFAULT_SETTINGS["stale_days"], ge=7, le=730)
    display_currency: str = Field("", pattern=r"^([A-Za-z]{3})?$")
    retention_days: int = Field(DEFAULT_SETTINGS["retention_days"], ge=1, le=3650)


@app.get("/api/settings")
def get_settings(user=Depends(current_user)):
    return repo.get_settings(user["user_id"])


@app.put("/api/settings")
def put_settings(body: SettingsIn, user=Depends(current_user)):
    s = body.model_dump()
    s["display_currency"] = s["display_currency"].upper()
    repo.put_settings(user["user_id"], s)
    return s


# ---------- analysis ----------
class RunIn(BaseModel):
    as_of: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


@app.post("/api/analysis/run", status_code=201)
def analysis_run(body: RunIn = RunIn(), user=Depends(current_user)):
    uid = user["user_id"]
    try:
        today = dt.date.fromisoformat(body.as_of) if body.as_of else dt.date.today()
    except ValueError:
        raise HTTPException(422, "as_of must be a real date (YYYY-MM-DD).")
    subs = repo.subs_with_usage(uid)
    if not subs:
        raise HTTPException(400, "No active subscriptions to analyse. Upload and import a file first.")
    result = run_analysis(subs, repo.get_settings(uid), today, repo.count_cancelled(uid))
    return repo.save_analysis(uid, result)


@app.get("/api/analysis")
def analysis_history(user=Depends(current_user)):
    return repo.list_analyses(user["user_id"])


@app.get("/api/analysis/{aid}")
def analysis_get(aid: int, user=Depends(current_user)):
    r = repo.get_analysis(user["user_id"], aid)
    if not r:
        raise HTTPException(404, "Analysis not found.")
    return r


@app.get("/api/recommendations")
def recommendations(user=Depends(current_user)):
    r = repo.latest_analysis(user["user_id"])
    if not r:
        return {"analysis_id": None, "recommendations": [], "message": "Run an analysis to see recommendations."}
    return {"analysis_id": r["analysis_id"], "as_of": r["as_of"], "recommendations": r["recommendations"]}


def _safe(v):
    """Neutralise spreadsheet formula injection in exported cells."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


@app.get("/api/analysis/{aid}/export.csv")
def export_csv(aid: int, user=Depends(current_user)):
    r = repo.get_analysis(user["user_id"], aid)
    if not r:
        raise HTTPException(404, "Analysis not found.")
    subs = {s["subscription_id"]: s for s in repo.subs_with_usage(user["user_id"], include_cancelled=True)}
    usage = {u["subscription_id"]: u for u in r["usage"]}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["priority_rank", "service", "plan", "currency", "monthly_cost", "annual_cost", "usage_status", "recommendation",
                "priority_score", "renewal_date", "days_to_renewal", "confidence", "potential_annual_saving", "evidence", "note"])
    for i, rec in enumerate(r["recommendations"], 1):
        s = subs.get(rec["subscription_id"])
        if not s:
            continue
        sv = (rec["estimated_savings"] or {}).get("amount")
        w.writerow([_safe(x) for x in [i, s["service_name"], s["plan_name"], s["currency"],
                                       round(monthly_cost(s["amount"], s["billing_cycle"]), 2),
                                       round(annual_cost(s["amount"], s["billing_cycle"]), 2),
                                       usage.get(s["subscription_id"], {}).get("status"), rec["headline"],
                                       rec["priority"]["score"], rec["urgency"]["renewal_date"], rec["urgency"]["days_remaining"],
                                       rec["confidence"], sv, " | ".join(rec["evidence"]), "Recommendation only; you decide."]])
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=subscription_report_{aid}.csv"})


@app.get("/api/subscriptions/{sid}/cancellation-guide")
def cancellation_guide(sid: int, rec_type: Optional[str] = None, user=Depends(current_user)):
    s = repo.get_sub(user["user_id"], sid)
    if not s:
        raise HTTPException(404, "Subscription not found.")
    return guides.build_guide(s, rec_type)


# ---------- data control / admin ----------
@app.delete("/api/data", status_code=204)
def delete_my_data(user=Depends(current_user)):
    uid = user["user_id"]
    for up in repo.list_uploads(uid):
        full = repo.get_upload(uid, up["file_id"])
        try:
            os.remove(full["stored_path"])
        except (OSError, TypeError):
            pass
    repo.delete_all_data(uid)
    return Response(status_code=204)


@app.get("/api/admin/metrics")
def admin_metrics(user=Depends(current_user)):
    admin = os.environ.get("SUBAGENT_ADMIN_EMAIL", "").lower()
    if not admin or user["email"] != admin:
        raise HTTPException(403, "Administrator access required.")
    return repo.admin_metrics()  # anonymised counts only; no private records


@app.get("/api/sample/{name}")
def sample_file(name: str):
    if name not in ("sample_subscriptions.csv", "sample_usage.csv"):
        raise HTTPException(404, "Unknown sample file.")
    return Response((SAMPLE / name).read_bytes(), media_type="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={name}"})


if FRONTEND.exists():
    app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")
