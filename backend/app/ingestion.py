"""File ingestion: parse CSV/XLSX, validate, normalise. Missing or suspicious values are flagged, never guessed."""
import datetime as dt
import re

import pandas as pd

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 2000

SUB_FIELDS = ["service_name", "category", "plan_name", "amount", "currency", "billing_cycle",
              "next_renewal_date", "start_date", "usage_frequency", "usage_units", "usage_period",
              "purpose", "notes"]
USAGE_FIELDS = ["service_name", "metric_name", "metric_value", "metric_unit", "period_start", "period_end"]
REQUIRED = {"subscriptions": ["service_name", "amount", "billing_cycle"],
            "usage": ["service_name", "metric_value"]}
ALIASES = {"usage_unit": "usage_units", "renewal_date": "next_renewal_date", "name": "service_name",
           "service": "service_name", "price": "amount", "cycle": "billing_cycle"}
CYCLES = {"monthly": "monthly", "month": "monthly", "yearly": "yearly", "year": "yearly",
          "annual": "yearly", "annually": "yearly", "quarterly": "quarterly", "quarter": "quarterly",
          "half_yearly": "half_yearly", "halfyearly": "half_yearly", "semi_annual": "half_yearly",
          "semiannual": "half_yearly", "weekly": "weekly", "week": "weekly"}
CATEGORY_HINTS = [
    ("Music", ("music", "spotify", "gaana", "wynk", "jiosaavn")),
    ("Cloud Storage", ("cloud", "drive", "storage", "dropbox", "icloud", "onedrive", "google one")),
    ("Streaming", ("stream", "netflix", "hotstar", "prime video", "disney", "youtube", "sonyliv", "zee5", "hulu")),
    ("Productivity", ("notion", "office", "microsoft 365", "canva", "evernote", "todoist", "grammarly")),
    ("Learning", ("coursera", "udemy", "duolingo", "skillshare", "edx")),
    ("Fitness", ("gym", "cult", "fitness", "peloton", "strava")),
    ("Gaming", ("xbox", "playstation", "game pass", "steam", "nintendo")),
]


class IngestError(ValueError):
    pass


def clean_text(v, maxlen=200) -> str:
    s = "" if v is None else str(v)
    s = re.sub(r"[\x00-\x1f\x7f]", " ", s).strip()
    return s[:maxlen]


def suggest_category(name: str) -> str:
    n = name.lower()
    for cat, words in CATEGORY_HINTS:
        if any(w in n for w in words):
            return cat
    return ""


def parse_date(s: str):
    """Return (iso_date | None, problem | None). Ambiguous day/month order is flagged, not guessed."""
    s = clean_text(s)
    if not s:
        return None, None
    try:
        m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[ T].*)?$", s)
        if m:
            return dt.date(int(m[1]), int(m[2]), int(m[3])).isoformat(), None
        m = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", s)
        if m:
            a, b, y = int(m[1]), int(m[2]), int(m[3])
            if a > 12:
                return dt.date(y, b, a).isoformat(), None
            if b > 12:
                return dt.date(y, a, b).isoformat(), None
            if a == b:
                return dt.date(y, a, b).isoformat(), None
            return None, f"Date '{s}' is ambiguous (day/month order). Enter it as YYYY-MM-DD."
        for fmt in ("%d %b %Y", "%d-%b-%Y", "%b %d, %Y", "%d %B %Y"):
            try:
                return dt.datetime.strptime(s, fmt).date().isoformat(), None
            except ValueError:
                pass
    except ValueError:
        pass
    return None, f"Date '{s}' is not recognised. Enter it as YYYY-MM-DD."


def parse_period(s: str):
    """'30 days', '2 months', '4 weeks', '60' -> days (int) or None."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(d|day|days|w|week|weeks|m|month|months|y|year|years)?",
                     clean_text(s).lower())
    if not m:
        return None
    mult = {"d": 1, "w": 7, "m": 30, "y": 365}[(m[2] or "d")[0]]
    days = int(round(float(m[1]) * mult))
    return days if days > 0 else None


def _issue(issues, field, level, msg):
    issues.append({"field": field, "level": level, "message": msg})


def validate_row(raw: dict):
    """Validate one subscription row. Returns (clean | None, issues, form_values).
    `form_values` are the normalised strings shown/edited in the review table."""
    g = lambda k: clean_text(raw.get(k, ""))
    form = {k: g(k) for k in SUB_FIELDS}
    issues, inferred = [], []
    if not form["service_name"]:
        _issue(issues, "service_name", "error", "Service name is required.")

    amount = None
    a = re.sub(r"[₹$€£\s,]", "", form["amount"])
    if not a:
        _issue(issues, "amount", "error", "Amount is required.")
    elif re.fullmatch(r"\d+(\.\d+)?", a):
        amount = float(a)
        form["amount"] = a
        if amount == 0:
            _issue(issues, "amount", "warning", "Amount is 0 (free plan?). No savings can be estimated.")
    else:
        _issue(issues, "amount", "error", f"Amount '{form['amount']}' is not a valid non-negative number.")

    cur = form["currency"].upper()
    form["currency"] = cur
    if not cur:
        _issue(issues, "currency", "error", "Currency is missing. It is never guessed; enter e.g. INR or USD.")
    elif not re.fullmatch(r"[A-Z]{3}", cur):
        _issue(issues, "currency", "error", "Currency must be a 3-letter code such as INR or USD.")

    key = form["billing_cycle"].lower().replace(" ", "_").replace("-", "_")
    cycle = CYCLES.get(key)
    if not key:
        _issue(issues, "billing_cycle", "error", "Billing cycle is required.")
    elif not cycle:
        _issue(issues, "billing_cycle", "error",
               f"Unsupported billing cycle '{form['billing_cycle']}'. Use monthly, quarterly, half-yearly, yearly or weekly.")
    else:
        form["billing_cycle"] = cycle

    renewal = start = None
    renewal, prob = parse_date(form["next_renewal_date"])
    if prob:
        _issue(issues, "next_renewal_date", "warning", prob)
    elif not form["next_renewal_date"]:
        _issue(issues, "next_renewal_date", "warning",
               "Renewal date is missing. It is not guessed, so renewal alerts are off for this service.")
    else:
        form["next_renewal_date"] = renewal
    start, prob = parse_date(form["start_date"])
    if prob:
        _issue(issues, "start_date", "warning", prob)
    elif start:
        form["start_date"] = start

    if not form["category"]:
        sug = suggest_category(form["service_name"])
        if sug:
            form["category"] = sug
            inferred.append("category")
            _issue(issues, "category", "warning", f"Category '{sug}' was inferred from the service name. Please confirm.")
        else:
            _issue(issues, "category", "warning", "Category is missing, so overlap detection cannot group this service.")

    usage = None
    if form["usage_frequency"] != "":
        try:
            val = float(form["usage_frequency"])
            if val < 0:
                raise ValueError
            days = parse_period(form["usage_period"])
            if not form["usage_units"]:
                _issue(issues, "usage_units", "warning", "Usage unit is missing, so usage is treated as unknown.")
            elif days is None:
                _issue(issues, "usage_period", "warning", "Usage period is missing or unreadable (e.g. '30 days'), so usage is treated as unknown.")
            else:
                usage = {"value": val, "unit": form["usage_units"], "period_days": days}
        except ValueError:
            _issue(issues, "usage_frequency", "warning", "Usage must be a non-negative number; it is treated as unknown.")

    clean = None
    if not any(i["level"] == "error" for i in issues):
        clean = {"service_name": form["service_name"], "category": form["category"], "plan_name": form["plan_name"],
                 "amount": amount, "currency": cur, "billing_cycle": cycle, "renewal_date": renewal,
                 "start_date": start, "purpose": form["purpose"], "notes": form["notes"],
                 "usage": usage, "inferred": inferred}
    return clean, issues, form


def validate_usage_row(raw: dict):
    g = lambda k: clean_text(raw.get(k, ""))
    form = {k: g(k) for k in USAGE_FIELDS}
    issues = []
    if not form["service_name"]:
        _issue(issues, "service_name", "error", "Service name is required.")
    val = None
    try:
        val = float(form["metric_value"])
        if val < 0:
            raise ValueError
    except ValueError:
        _issue(issues, "metric_value", "error", "metric_value must be a non-negative number.")
    ps, p1 = parse_date(form["period_start"])
    pe, p2 = parse_date(form["period_end"])
    for f, p in (("period_start", p1), ("period_end", p2)):
        if p:
            _issue(issues, f, "warning", p)
    days = (dt.date.fromisoformat(pe) - dt.date.fromisoformat(ps)).days + 1 if ps and pe else None
    if days is not None and days <= 0:
        _issue(issues, "period_end", "error", "period_end must be on or after period_start.")
        days = None
    if days is None and not any(i["level"] == "error" for i in issues):
        _issue(issues, "period_start", "warning", "Usage period is missing, so rate-based thresholds cannot be applied.")
    clean = None
    if not any(i["level"] == "error" for i in issues):
        clean = {"service_name": form["service_name"], "metric_name": form["metric_name"] or "usage",
                 "metric_value": val, "metric_unit": form["metric_unit"], "period_start": ps, "period_end": pe,
                 "period_days": days}
    return clean, issues, form


def read_table(path: str, ext: str) -> pd.DataFrame:
    try:
        if ext == "csv":
            return pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
        return pd.read_excel(path, dtype=str, keep_default_na=False, engine="openpyxl")
    except Exception as e:  # malformed file
        raise IngestError(f"The file could not be read ({type(e).__name__}). Check it is a valid {ext.upper()} file.")


def build_preview(path: str, ext: str, kind: str, existing_keys=frozenset()) -> dict:
    df = read_table(path, ext)
    cols = []
    for c in df.columns:
        n = re.sub(r"\s+", "_", str(c).strip().lower())
        cols.append(ALIASES.get(n, n) if kind == "subscriptions" else n)
    df.columns = cols
    missing = [c for c in REQUIRED[kind] if c not in cols]
    if missing:
        raise IngestError(f"Missing required column(s): {', '.join(missing)}. Download the sample template to see the expected columns.")
    if df.empty:
        raise IngestError("The file has no data rows.")
    if len(df) > MAX_ROWS:
        raise IngestError(f"The file has {len(df)} rows; the limit is {MAX_ROWS}.")
    fields = SUB_FIELDS if kind == "subscriptions" else USAGE_FIELDS
    rows, seen = [], {}
    for n, rec in enumerate(df.to_dict("records"), start=2):  # row 1 is the header
        raw = {k: clean_text(rec.get(k, "")) for k in fields}
        if not any(raw.values()):
            continue
        if kind == "subscriptions":
            clean, issues, form = validate_row(raw)
            key = (form["service_name"].lower(), form["plan_name"].lower())
            if form["service_name"] and key in seen:
                _issue(issues, "service_name", "warning", f"Possible duplicate of row {seen[key]} in this file.")
            elif form["service_name"]:
                seen[key] = n
            dup_existing = key in existing_keys
            if dup_existing:
                _issue(issues, "service_name", "warning", "A subscription with this name and plan is already in your records.")
        else:
            clean, issues, form = validate_usage_row(raw)
            dup_existing = False
        status = "error" if any(i["level"] == "error" for i in issues) else "warning" if issues else "ok"
        rows.append({"row": n, "status": status, "issues": issues, "values": form, "original": raw,
                     "inferred": clean["inferred"] if clean and kind == "subscriptions" else [],
                     "suggest_include": status != "error" and not dup_existing})
    ignored = [c for c in cols if c not in fields]
    return {"kind": kind, "rows": rows, "ignored_columns": ignored,
            "summary": {"total": len(rows), "ok": sum(r["status"] == "ok" for r in rows),
                        "warnings": sum(r["status"] == "warning" for r in rows),
                        "errors": sum(r["status"] == "error" for r in rows)}}
