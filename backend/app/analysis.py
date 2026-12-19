"""Deterministic calculations: costs, usage, renewals, overlap. No AI is used for any number here."""
import datetime as dt
import re
from collections import defaultdict
from itertools import combinations

DEFAULT_SETTINGS = {
    "low_usage_active_day_ratio": 0.2,   # active days / period days below this = low
    "low_usage_min_sessions_30d": 2.0,   # sessions per 30 days below this = low
    "low_usage_min_hours_30d": 2.0,      # hours per 30 days below this = low
    "high_cost_monthly": 500.0,          # nominal monthly cost (in the subscription's own currency) counted as 'high'
    "reminder_days": 14,
    "stale_days": 90,
    "display_currency": "",              # display preference only; amounts are never converted
    "retention_days": 365,
}
CYCLE_MONTHS = {"monthly": 1, "quarterly": 3, "half_yearly": 6, "yearly": 12}
CYCLE_RULES = ("monthly = amount; quarterly = amount/3; half-yearly = amount/6; yearly = amount/12; "
               "weekly = amount x 52 / 12 (estimate). Annual cost = monthly x 12 (weekly is an estimate).")


def monthly_cost(amount: float, cycle: str) -> float:
    if cycle == "weekly":
        return amount * 52 / 12
    return amount / CYCLE_MONTHS[cycle]


def annual_cost(amount: float, cycle: str) -> float:
    return monthly_cost(amount, cycle) * 12


def cost_summary(subs) -> dict:
    """Totals are kept per currency; currencies are never combined."""
    out = {}
    for s in subs:
        m, a = monthly_cost(s["amount"], s["billing_cycle"]), annual_cost(s["amount"], s["billing_cycle"])
        d = out.setdefault(s["currency"], {"monthly": 0.0, "annual": 0.0, "count": 0, "by_category": {},
                                           "by_service": [], "has_estimates": False})
        d["monthly"] += m
        d["annual"] += a
        d["count"] += 1
        cat = s.get("category") or "Uncategorised"
        c = d["by_category"].setdefault(cat, {"monthly": 0.0, "annual": 0.0, "count": 0})
        c["monthly"] += m
        c["annual"] += a
        c["count"] += 1
        est = s["billing_cycle"] == "weekly"
        d["has_estimates"] |= est
        d["by_service"].append({"subscription_id": s["subscription_id"], "service_name": s["service_name"],
                                "category": cat, "billing_cycle": s["billing_cycle"], "monthly": round(m, 2),
                                "annual": round(a, 2), "estimated": est})
    for d in out.values():
        d["monthly"], d["annual"] = round(d["monthly"], 2), round(d["annual"], 2)
        for c in d["by_category"].values():
            c["monthly"], c["annual"] = round(c["monthly"], 2), round(c["annual"], 2)
        d["by_service"].sort(key=lambda x: -x["monthly"])
    return out


def usage_assessment(usage, st) -> dict:
    """status: unknown | zero | low | ok | not_assessable.  Missing usage is 'unknown', never 'zero'."""
    if not usage:
        return {"status": "unknown", "evidence": "No usage data was supplied, so usage is unknown (not zero).", "detail": None}
    v, unit, days = usage["value"], (usage.get("unit") or "").strip(), usage.get("period_days")
    src = f" Source: {usage['source']}." if usage.get("source") else ""
    when = f"{days}-day period" if days else "supplied period"
    detail = {"value": v, "unit": unit, "period_days": days}
    if v == 0:
        return {"status": "zero", "detail": detail,
                "evidence": f"Recorded usage is 0 {unit} in the {when}.{src}"}
    u = unit.lower()
    if days and "day" in u:
        if v > days:
            return {"status": "not_assessable", "detail": detail,
                    "evidence": f"Active days ({v:g}) exceed the period ({days} days); the usage record looks inconsistent. Please correct it."}
        ratio, thr = v / days, st["low_usage_active_day_ratio"]
        detail["ratio"] = round(ratio, 3)
        low = ratio < thr
        return {"status": "low" if low else "ok", "detail": detail,
                "evidence": f"Active on {v:g} of {days} days ({ratio:.0%}) in the supplied {days}-day period; the low-usage threshold is {thr:.0%}.{src}"}
    for word, key, label in (("session", "low_usage_min_sessions_30d", "sessions"), ("hour", "low_usage_min_hours_30d", "hours")):
        if days and word in u:
            per30, thr = v / days * 30, st[key]
            detail["per_30_days"] = round(per30, 2)
            return {"status": "low" if per30 < thr else "ok", "detail": detail,
                    "evidence": f"{v:g} {label} in {days} days (about {per30:.1f} per 30 days); the low-usage threshold is {thr:g} per 30 days.{src}"}
    return {"status": "not_assessable", "detail": detail,
            "evidence": f"Usage of {v:g} {unit} over the {when} was recorded, but no comparable threshold exists for this unit. Only zero usage is flagged.{src}"}


def renewal_info(s, today: dt.date, st) -> dict:
    r = s.get("renewal_date")
    base = {"renewal_date": r, "estimated_charge": s["amount"], "currency": s["currency"],
            "billing_cycle": s["billing_cycle"]}
    if not r:
        return {**base, "state": "missing", "days_remaining": None, "within_window": False}
    d = (dt.date.fromisoformat(r) - today).days
    state = "past" if d < 0 else "upcoming" if d <= st["reminder_days"] else "later"
    return {**base, "state": state, "days_remaining": d, "within_window": 0 <= d <= st["reminder_days"]}


def is_stale(s, today: dt.date, st) -> bool:
    try:
        ts = dt.datetime.fromisoformat(s.get("updated_at") or s["imported_at"]).date()
    except (KeyError, ValueError):
        return False
    return (today - ts).days > st["stale_days"]


_STOP = {"and", "the", "for", "with", "your", "from", "that", "this", "into", "have", "using"}


def _tokens(t: str) -> set:
    return {w for w in re.findall(r"[a-z]+", (t or "").lower()) if len(w) >= 4 and w not in _STOP}


def detect_overlap(subs) -> list:
    """Potential overlap = same category, or closely matching declared purpose. Never 'confirmed' unless the user confirms."""
    cand = [s for s in subs if s.get("overlap_status") != "dismissed"]
    parent = {s["subscription_id"]: s["subscription_id"] for s in cand}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    pair_reason = {}
    for a, b in combinations(cand, 2):
        ca, cb = (a.get("category") or "").strip().lower(), (b.get("category") or "").strip().lower()
        why = None
        if ca and ca == cb:
            why = f"{a['service_name']} and {b['service_name']} are both in the category '{a['category']}'."
        else:
            ta, tb = _tokens(a.get("purpose")), _tokens(b.get("purpose"))
            if ta and tb and len(ta & tb) / len(ta | tb) >= 0.5:
                why = (f"The declared purposes are similar ('{a['purpose']}' vs '{b['purpose']}') "
                       f"for {a['service_name']} and {b['service_name']}.")
        if why:
            pair_reason[(a["subscription_id"], b["subscription_id"])] = why
            parent[find(a["subscription_id"])] = find(b["subscription_id"])
    groups = defaultdict(list)
    for s in cand:
        groups[find(s["subscription_id"])].append(s)
    out = []
    for members in groups.values():
        if len(members) < 2:
            continue
        ids = {m["subscription_id"] for m in members}
        reasons = [r for (x, y), r in pair_reason.items() if x in ids and y in ids]
        by_cur = defaultdict(float)
        mem = []
        for m in members:
            mc = monthly_cost(m["amount"], m["billing_cycle"])
            by_cur[m["currency"]] += mc
            mem.append({"subscription_id": m["subscription_id"], "service_name": m["service_name"],
                        "plan_name": m.get("plan_name"), "monthly": round(mc, 2), "currency": m["currency"],
                        "state": "confirmed" if m.get("overlap_status") == "confirmed" else "potential"})
        out.append({"label": "potential overlap", "members": mem, "reasons": reasons,
                    "combined_monthly": {k: round(v, 2) for k, v in by_cur.items()},
                    "note": "Similar services can still serve different needs. Only you can confirm whether they duplicate each other."})
    out.sort(key=lambda g: -sum(g["combined_monthly"].values()))
    return out
