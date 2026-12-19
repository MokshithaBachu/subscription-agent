"""Unit tests for the deterministic logic (maps to PRD test cases TC03-TC12)."""
import datetime as dt

from app import guides
from app.analysis import DEFAULT_SETTINGS as ST, cost_summary, detect_overlap, monthly_cost, usage_assessment
from app.ingestion import parse_date, validate_row
from app.recommend import run_analysis

TODAY = dt.date(2026, 12, 19)


def sub(i, name, amount=100, cycle="monthly", cur="INR", cat="Streaming", renewal="2027-06-01", usage=None, **kw):
    return {"subscription_id": i, "service_name": name, "category": cat, "plan_name": kw.pop("plan", ""),
            "amount": amount, "currency": cur, "billing_cycle": cycle, "renewal_date": renewal, "purpose": kw.pop("purpose", ""),
            "usage": usage, "imported_at": "2026-12-01T10:00:00", "updated_at": "2026-12-01T10:00:00", **kw}


def rec_for(subs, sid):
    return next(r for r in run_analysis(subs, dict(ST), TODAY)["recommendations"] if r["subscription_id"] == sid)


def test_tc03_missing_renewal_not_invented():
    clean, issues, _ = validate_row({"service_name": "A", "amount": "10", "currency": "INR", "billing_cycle": "monthly"})
    assert clean["renewal_date"] is None
    assert any(i["field"] == "next_renewal_date" and i["level"] == "warning" for i in issues)


def test_tc04_annual_normalised():
    assert monthly_cost(2400, "yearly") == 200
    assert monthly_cost(300, "quarterly") == 100
    assert round(monthly_cost(10, "weekly"), 2) == 43.33


def test_tc05_mixed_currencies_kept_separate():
    t = cost_summary([sub(1, "A", 100, cur="INR"), sub(2, "B", 5, cur="USD")])
    assert set(t) == {"INR", "USD"} and t["INR"]["monthly"] == 100 and t["USD"]["monthly"] == 5


def test_tc06_no_usage_is_unknown_not_zero():
    a = usage_assessment(None, ST)
    assert a["status"] == "unknown"
    assert rec_for([sub(1, "A")], 1)["confidence"] == "low"


def test_tc07_low_usage_flagged_with_period_and_evidence():
    a = usage_assessment({"value": 1, "unit": "days", "period_days": 60}, ST)
    assert a["status"] == "low" and "60" in a["evidence"]


def test_prd_worked_example():
    s = sub(1, "StreamYear", 2400, "yearly", renewal="2026-12-24", usage={"value": 1, "unit": "days", "period_days": 60})
    r = rec_for([s], 1)
    assert r["type"] == "review" and r["headline"] == "Review before renewal"
    assert r["estimated_savings"]["amount"] == 2400


def test_tc08_similar_categories_potential_overlap():
    g = detect_overlap([sub(1, "A"), sub(2, "B"), sub(3, "C", cat="Music")])
    assert len(g) == 1 and g[0]["label"] == "potential overlap" and g[0]["reasons"]
    assert all(m["state"] == "potential" for m in g[0]["members"])


def test_overlap_dismissed_removes_member():
    assert detect_overlap([sub(1, "A"), sub(2, "B", overlap_status="dismissed")]) == []


def test_tc09_renewal_within_window_prioritised():
    soon = sub(1, "Soon", renewal="2026-12-22", usage={"value": 0, "unit": "days", "period_days": 30})
    later = sub(2, "Later", renewal="2027-06-01", usage={"value": 0, "unit": "days", "period_days": 30})
    recs = run_analysis([later, soon], dict(ST), TODAY)["recommendations"]
    assert recs[0]["service_name"] == "Soon" and recs[0]["renewal_flag"] and recs[0]["urgency"]["level"] == "high"


def test_tc10_stale_or_incomplete_lowers_confidence():
    s = sub(1, "A", renewal=None, usage={"value": 20, "unit": "days", "period_days": 30}, updated_at="2026-01-01T00:00:00")
    r = rec_for([s], 1)
    assert r["confidence"] in ("low", "medium") and "Reduced" in r["confidence_note"]


def test_tc11_generic_guide_labelled_and_no_url():
    g = guides.build_guide(sub(1, "Unknown Service"), kb=[])
    assert g["guidance_type"] == "generic" and g["official_url"] is None and "Generic" in g["label"]


def test_verified_guide_shows_url_only_when_verified():
    kb = [{"match": ["acme"], "name": "Acme", "official_url": "https://acme.test/account", "verified": True, "verified_on": "2026-12-01"}]
    assert guides.build_guide(sub(1, "Acme TV"), kb=kb)["official_url"] == "https://acme.test/account"
    kb[0]["verified"] = False
    assert guides.build_guide(sub(1, "Acme TV"), kb=kb)["official_url"] is None


def test_tc12_keep_stops_cancellation_prompts():
    s = sub(1, "A", 900, usage={"value": 0, "unit": "days", "period_days": 30}, user_decision="keep")
    r = rec_for([s], 1)
    assert r["type"] == "keep" and r["priority"]["score"] == 0


def test_confirmed_overlap_with_low_usage_suggests_cancelling():
    z = {"value": 0, "unit": "days", "period_days": 30}
    a, b = sub(1, "A", usage=z, overlap_status="confirmed"), sub(2, "B", usage={"value": 25, "unit": "days", "period_days": 30}, overlap_status="confirmed")
    assert rec_for([a, b], 1)["type"] == "consider_cancelling"
    assert rec_for([a, b], 2)["type"] == "review"


def test_ambiguous_date_flagged_not_guessed():
    assert parse_date("05/06/2027")[0] is None and parse_date("25/06/2027")[0] == "2027-06-25"


def test_priority_factors_are_explained():
    r = rec_for([sub(1, "A", usage={"value": 0, "unit": "days", "period_days": 30})], 1)
    assert sum(f["points"] for f in r["priority"]["factors"]) == r["priority"]["score"]
