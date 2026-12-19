"""Data access. Every query filters by user_id so one user can never read another user's records."""
import datetime as dt
import json

from . import db
from .analysis import DEFAULT_SETTINGS


def now() -> str:
    return dt.datetime.now().replace(microsecond=0).isoformat()


def _row(r):
    return dict(r) if r else None


# ---- users / settings
def create_user(email, pw_hash):
    with db.conn() as c:
        return c.execute("INSERT INTO users(email,pw_hash,created_at) VALUES(?,?,?)", (email, pw_hash, now())).lastrowid


def user_by_email(email):
    with db.conn() as c:
        return _row(c.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone())


def user_by_id(uid):
    with db.conn() as c:
        return _row(c.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone())


def get_settings(uid):
    u = user_by_id(uid)
    return {**DEFAULT_SETTINGS, **json.loads(u["preferences"] or "{}")}


def put_settings(uid, s):
    with db.conn() as c:
        c.execute("UPDATE users SET preferences=? WHERE user_id=?", (json.dumps(s), uid))


# ---- uploads
def add_upload(uid, filename, ftype, kind, path):
    with db.conn() as c:
        return c.execute("INSERT INTO uploaded_files(user_id,filename,file_type,kind,stored_path,upload_time,processing_status) VALUES(?,?,?,?,?,?,?)",
                         (uid, filename, ftype, kind, str(path), now(), "uploaded")).lastrowid


def get_upload(uid, fid):
    with db.conn() as c:
        return _row(c.execute("SELECT * FROM uploaded_files WHERE file_id=? AND user_id=?", (fid, uid)).fetchone())


def set_upload_status(uid, fid, status):
    with db.conn() as c:
        c.execute("UPDATE uploaded_files SET processing_status=? WHERE file_id=? AND user_id=?", (status, fid, uid))


def list_uploads(uid):
    with db.conn() as c:
        return [dict(r) for r in c.execute("SELECT file_id,filename,file_type,kind,upload_time,processing_status FROM uploaded_files WHERE user_id=? ORDER BY file_id DESC", (uid,))]


def delete_upload(uid, fid, delete_records=False):
    with db.conn() as c:
        if delete_records:
            c.execute("DELETE FROM subscriptions WHERE user_id=? AND source_file_id=?", (uid, fid))
        c.execute("DELETE FROM uploaded_files WHERE file_id=? AND user_id=?", (fid, uid))


# ---- subscriptions
def _sub(r):
    d = dict(r)
    d["provenance"] = json.loads(d["provenance"] or "{}")
    d["original_values"] = json.loads(d["original_values"]) if d["original_values"] else None
    return d


def existing_keys(uid):
    with db.conn() as c:
        return {((r["service_name"] or "").lower(), (r["plan_name"] or "").lower())
                for r in c.execute("SELECT service_name,plan_name FROM subscriptions WHERE user_id=? AND status='active'", (uid,))}


def insert_subscription(uid, clean, file_id, original, inferred, source_name):
    t = now()
    with db.conn() as c:
        sid = c.execute(
            """INSERT INTO subscriptions(user_id,service_name,category,plan_name,amount,currency,billing_cycle,renewal_date,
               start_date,purpose,notes,provenance,original_values,source_file_id,imported_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (uid, clean["service_name"], clean["category"], clean["plan_name"], clean["amount"], clean["currency"],
             clean["billing_cycle"], clean["renewal_date"], clean["start_date"], clean["purpose"], clean["notes"],
             json.dumps({"inferred": inferred, "user_edited": []}), json.dumps(original) if original else None,
             file_id, t, t)).lastrowid
        if clean.get("usage"):
            u = clean["usage"]
            c.execute("INSERT INTO usage_records(user_id,subscription_id,period_days,metric_name,metric_value,metric_unit,source_file) VALUES(?,?,?,?,?,?,?)",
                      (uid, sid, u["period_days"], "usage", u["value"], u["unit"], source_name))
    return sid


def insert_usage(uid, sub_id, u, source_name):
    with db.conn() as c:
        c.execute("INSERT INTO usage_records(user_id,subscription_id,period_start,period_end,period_days,metric_name,metric_value,metric_unit,source_file) VALUES(?,?,?,?,?,?,?,?,?)",
                  (uid, sub_id, u["period_start"], u["period_end"], u["period_days"], u["metric_name"],
                   u["metric_value"], u["metric_unit"], source_name))


def find_subs_by_name(uid, name):
    with db.conn() as c:
        return [_sub(r) for r in c.execute("SELECT * FROM subscriptions WHERE user_id=? AND lower(service_name)=lower(?) AND status='active'", (uid, name))]


def get_sub(uid, sid):
    with db.conn() as c:
        r = c.execute("SELECT * FROM subscriptions WHERE subscription_id=? AND user_id=?", (sid, uid)).fetchone()
        return _sub(r) if r else None


def subs_with_usage(uid, include_cancelled=False):
    q = "SELECT * FROM subscriptions WHERE user_id=?" + ("" if include_cancelled else " AND status='active'") + " ORDER BY subscription_id"
    with db.conn() as c:
        subs = [_sub(r) for r in c.execute(q, (uid,))]
        for s in subs:
            u = c.execute("SELECT * FROM usage_records WHERE subscription_id=? AND user_id=? ORDER BY COALESCE(period_end,'') DESC, usage_id DESC LIMIT 1",
                          (s["subscription_id"], uid)).fetchone()
            s["usage"] = ({"value": u["metric_value"], "unit": u["metric_unit"], "period_days": u["period_days"],
                           "source": u["source_file"], "metric_name": u["metric_name"], "period_end": u["period_end"]} if u else None)
    return subs


def update_sub(uid, sid, fields: dict):
    if not fields:
        return
    fields = {**fields, "updated_at": now()}
    cols = ", ".join(f"{k}=?" for k in fields)
    with db.conn() as c:
        c.execute(f"UPDATE subscriptions SET {cols} WHERE subscription_id=? AND user_id=?", (*fields.values(), sid, uid))


def delete_sub(uid, sid):
    with db.conn() as c:
        return c.execute("DELETE FROM subscriptions WHERE subscription_id=? AND user_id=?", (sid, uid)).rowcount


def delete_all_data(uid):
    with db.conn() as c:
        for t in ("subscriptions", "analysis_runs", "user_actions", "uploaded_files"):
            c.execute(f"DELETE FROM {t} WHERE user_id=?", (uid,))
        paths = []
    return paths


def count_cancelled(uid):
    with db.conn() as c:
        return c.execute("SELECT COUNT(*) FROM subscriptions WHERE user_id=? AND status='cancelled'", (uid,)).fetchone()[0]


# ---- analysis / actions
def save_analysis(uid, result):
    t = now()
    snap = {"subscription_count": result["totals"] and sum(v["count"] for v in result["totals"].values()) or 0,
            "as_of": result["as_of"]}
    with db.conn() as c:
        aid = c.execute("INSERT INTO analysis_runs(user_id,created_at,data_snapshot,totals,data_quality_status,result) VALUES(?,?,?,?,?,?)",
                        (uid, t, json.dumps(snap), json.dumps(result["totals"]), result["data_quality"]["status"], "{}")).lastrowid
        for r in result["recommendations"]:
            r["recommendation_id"] = c.execute(
                "INSERT INTO recommendations(analysis_id,user_id,subscription_id,type,priority,evidence,estimated_savings,confidence,generated_at,payload) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (aid, uid, r["subscription_id"], r["type"], r["priority"]["score"], json.dumps(r["evidence"]),
                 (r["estimated_savings"] or {}).get("amount"), r["confidence"], t, "{}")).lastrowid
        result["analysis_id"], result["created_at"] = aid, t
        c.execute("UPDATE analysis_runs SET result=? WHERE analysis_id=?", (json.dumps(result), aid))
    return result


def get_analysis(uid, aid):
    with db.conn() as c:
        r = c.execute("SELECT result FROM analysis_runs WHERE analysis_id=? AND user_id=?", (aid, uid)).fetchone()
    return json.loads(r["result"]) if r else None


def latest_analysis(uid):
    with db.conn() as c:
        r = c.execute("SELECT result FROM analysis_runs WHERE user_id=? ORDER BY analysis_id DESC LIMIT 1", (uid,)).fetchone()
    return json.loads(r["result"]) if r else None


def list_analyses(uid):
    with db.conn() as c:
        return [{"analysis_id": r["analysis_id"], "created_at": r["created_at"], "data_quality_status": r["data_quality_status"],
                 "totals": json.loads(r["totals"]), "snapshot": json.loads(r["data_snapshot"])}
                for r in c.execute("SELECT * FROM analysis_runs WHERE user_id=? ORDER BY analysis_id DESC LIMIT 50", (uid,))]


def record_action(uid, sub_id, rec_id, choice, status):
    with db.conn() as c:
        c.execute("INSERT INTO user_actions(user_id,subscription_id,recommendation_id,user_choice,status,updated_at) VALUES(?,?,?,?,?,?)",
                  (uid, sub_id, rec_id, choice, status, now()))


def admin_metrics():
    with db.conn() as c:
        q = lambda t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        return {"users": q("users"), "subscriptions": q("subscriptions"), "uploads": q("uploaded_files"), "analysis_runs": q("analysis_runs")}
