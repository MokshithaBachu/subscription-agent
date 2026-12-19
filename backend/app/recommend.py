"""Explainable recommendation engine. Every recommendation shows its evidence, factors, confidence and limits."""
import datetime as dt

from .analysis import (annual_cost, cost_summary, detect_overlap, is_stale, monthly_cost, renewal_info,
                       usage_assessment)

LABELS = {"keep": "Keep", "review": "Review", "downgrade": "Consider downgrading",
          "consider_cancelling": "Consider cancelling"}
TIER_WORDS = ("premium", "pro", "plus", "family", "ultimate", "max", "unlimited", "duo")
DISCLAIMER = "This is a recommendation, not an action. Nothing has been cancelled or changed, and the final decision is yours."
USAGE_POINTS = {"zero": 35, "low": 28, "unknown": 12, "not_assessable": 5, "ok": 0}


def _urgency(ren):
    d = ren["days_remaining"]
    if ren["state"] == "missing":
        return {"level": "unknown", "days_remaining": None, "renewal_date": None,
                "message": "No renewal date recorded, so urgency cannot be assessed."}
    if ren["state"] == "past":
        return {"level": "unknown", "days_remaining": d, "renewal_date": ren["renewal_date"],
                "message": f"The recorded renewal date ({ren['renewal_date']}) has passed. Update it to restore renewal alerts."}
    level = "high" if d <= 3 else "medium" if d <= 7 else "low" if ren["within_window"] else "none"
    msg = f"Renews in {d} day(s) on {ren['renewal_date']}." if level != "none" else f"Next renewal {ren['renewal_date']} ({d} days away)."
    return {"level": level, "days_remaining": d, "renewal_date": ren["renewal_date"], "message": msg}


def recommend(s, ua, ov, ren, st, today) -> dict:
    cur, amt, cyc = s["currency"], s["amount"], s["billing_cycle"]
    monthly, annual = monthly_cost(amt, cyc), annual_cost(amt, cyc)
    us = ua["status"]
    low = us in ("zero", "low")
    high_cost = monthly >= st["high_cost_monthly"]
    stale = is_stale(s, today, st)
    urg = _urgency(ren)

    if s.get("user_decision") == "keep":
        t, reason = "keep", "You chose to keep this subscription, so cancellation prompts are paused."
    elif low and ov == "confirmed":
        t, reason = "consider_cancelling", "Usage is low and you confirmed this service overlaps with another."
    elif low and high_cost:
        t, reason = "consider_cancelling", "Recorded usage is low while the recurring cost is high."
    elif low and us == "low" and any(w in (s.get("plan_name") or "").lower() for w in TIER_WORDS):
        t, reason = "downgrade", "Usage is low and the plan name suggests a higher tier; a lower plan may fit (verify plan options with the provider)."
    elif low:
        t, reason = "review", "Recorded usage is low in the supplied period."
    elif ov == "confirmed":
        t, reason = "review", "You confirmed an overlap. Decide which of the overlapping services to keep."
    elif ov == "potential":
        t, reason = "review", "This service may overlap with another one. Compare them and confirm or dismiss the overlap."
    elif us == "unknown":
        t, reason = "review", "There is no usage data, so value cannot be judged. Add usage records for a stronger recommendation."
    else:
        t, reason = "keep", "Recorded usage and cost give no sign of a problem."

    evidence = [ua["evidence"], f"Cost: {cur} {monthly:,.2f} per month, {cur} {annual:,.2f} per year ({cyc.replace('_', '-')} billing)."]
    if ov:
        evidence.append("Potential overlap with similar services: see the overlap list." if ov == "potential" else "You confirmed this service overlaps with another.")
    if urg["level"] not in ("unknown",):
        evidence.append(urg["message"])
    else:
        evidence.append(urg["message"])
    if s.get("purpose"):
        evidence.append(f"Your declared purpose: {s['purpose']}.")

    # Confidence: how complete and fresh the data behind the recommendation is.
    levels = ["low", "medium", "high"]
    idx = 0 if us == "unknown" else 2
    notes = []
    if us == "unknown":
        notes.append("no usage data")
    if ren["state"] in ("missing", "past"):
        idx = max(0, idx - 1)
        notes.append("renewal date missing or out of date")
    if stale:
        idx = max(0, idx - 1)
        notes.append(f"record not confirmed for over {st['stale_days']} days")
    if not s.get("category"):
        idx = max(0, idx - 1)
        notes.append("no category")
    confidence = levels[idx]
    conf_note = ("Based on complete, recent data." if not notes else "Reduced because of: " + ", ".join(notes) + ". Please verify.")

    # Estimated savings only from available values and stated assumptions.
    savings = None
    if t == "consider_cancelling" or (t == "review" and (low or ov)):
        savings = {"amount": round(annual, 2), "currency": cur,
                   "assumption": "Annual cost avoided if you cancel at the next renewal, with no refund or fee. Subject to provider terms."}
    elif t == "downgrade":
        savings = {"amount": None, "currency": cur, "assumption": "Depends on the price of the lower plan, which was not supplied."}

    # Transparent priority score: value concern and urgency are shown as separate factors.
    f_usage = USAGE_POINTS[us]
    f_overlap = {"confirmed": 15, "potential": 8}.get(ov, 0)
    f_cost = min(20, round(20 * monthly / st["high_cost_monthly"])) if (f_usage > 5 or f_overlap) else 0
    d = urg["days_remaining"]
    f_renew = 0 if d is None or d < 0 else 25 if d <= 3 else 18 if d <= 7 else 10 if ren["within_window"] else 0
    f_data = 5 if (ren["state"] in ("missing", "past") or stale) else 0
    factors = [
        {"name": "Usage (value)", "points": f_usage, "max": 35, "detail": f"usage is {us.replace('_', ' ')}"},
        {"name": "Recurring cost (value)", "points": f_cost, "max": 20, "detail": f"{cur} {monthly:,.2f}/month; counts only when value is in question"},
        {"name": "Overlap (value)", "points": f_overlap, "max": 15, "detail": ov or "none detected"},
        {"name": "Renewal proximity (urgency)", "points": f_renew, "max": 25, "detail": urg["message"]},
        {"name": "Data needs verification", "points": f_data, "max": 5, "detail": "renewal date or record age" if f_data else "data looks current"},
    ]
    score = 0 if t == "keep" else sum(f["points"] for f in factors)
    flag = ren["within_window"] and t in ("review", "consider_cancelling", "downgrade")
    headline = LABELS[t] + (" before renewal" if flag else "")
    snoozed = bool(s.get("remind_until")) and s.get("user_decision") == "remind_later" and s["remind_until"] > today.isoformat()
    return {"subscription_id": s["subscription_id"], "service_name": s["service_name"], "plan_name": s.get("plan_name"),
            "type": t, "label": LABELS[t], "headline": headline, "reason": reason, "evidence": evidence,
            "confidence": confidence, "confidence_note": conf_note, "estimated_savings": savings,
            "priority": {"score": score, "scale": "0-100 (higher = look at it sooner)", "factors": factors},
            "urgency": urg, "renewal_flag": flag, "snoozed": snoozed, "user_decision": s.get("user_decision"),
            "disclaimer": DISCLAIMER}


def run_analysis(subs, settings, today: dt.date, cancelled_count: int = 0) -> dict:
    totals = cost_summary(subs)
    overlaps = detect_overlap(subs)
    ov_state = {m["subscription_id"]: m["state"] for g in overlaps for m in g["members"]}
    usage_rows, renewals, recs = [], [], []
    for s in subs:
        ua = usage_assessment(s.get("usage"), settings)
        ren = renewal_info(s, today, settings)
        usage_rows.append({"subscription_id": s["subscription_id"], "service_name": s["service_name"], **ua})
        renewals.append({"subscription_id": s["subscription_id"], "service_name": s["service_name"], **ren})
        recs.append(recommend(s, ua, ov_state.get(s["subscription_id"]), ren, settings, today))
    recs.sort(key=lambda r: (r["snoozed"], -r["priority"]["score"], r["service_name"].lower()))
    renewals.sort(key=lambda r: (r["days_remaining"] is None, r["days_remaining"] if r["days_remaining"] is not None else 0))
    dq = {"no_usage_data": sum(u["status"] == "unknown" for u in usage_rows),
          "missing_renewal_date": sum(r["state"] == "missing" for r in renewals),
          "past_renewal_date": sum(r["state"] == "past" for r in renewals),
          "stale_records": sum(is_stale(s, today, settings) for s in subs)}
    status = "no_data" if not subs else "complete" if not any(dq.values()) else "partial"
    return {"as_of": today.isoformat(), "totals": totals, "usage": usage_rows, "renewals": renewals,
            "overlaps": overlaps, "recommendations": recs, "settings_used": settings,
            "data_quality": {"status": status, **dq}, "user_marked_cancelled": cancelled_count}
