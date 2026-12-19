"""Cancellation / downgrade guidance. Provider-specific details are shown only when verified; otherwise a labelled generic checklist."""
import json
import pathlib

_KB_PATH = pathlib.Path(__file__).with_name("provider_guides.json")
STATUS_OPTIONS = ["I cancelled", "Keep subscription", "Remind me later"]
DISCLAIMER = ("This tool does not cancel, change or contact anything. Follow the steps yourself, and rely on the provider's "
              "own terms. This is not legal or financial advice.")


def load_kb():
    try:
        return json.loads(_KB_PATH.read_text()).get("providers", [])
    except (OSError, ValueError):
        return []


def _lookup(name: str, kb):
    n = name.lower()
    for p in kb:
        if any(m.lower() in n for m in p.get("match", [])):
            return p
    return None


def build_guide(sub: dict, rec_type=None, kb=None) -> dict:
    kb = load_kb() if kb is None else kb
    action = "downgrade" if rec_type == "downgrade" else "cancel"
    verb = "change your plan" if action == "downgrade" else "cancel"
    p = _lookup(sub["service_name"], kb)
    verified = bool(p and p.get("verified") and p.get("official_url"))
    steps = [
        f"Open {sub['service_name']} using its official website or app (type the address yourself rather than following links in emails).",
        "Sign in and go to Account, Billing, Membership or Subscription settings.",
    ]
    if sub.get("renewal_date"):
        steps.append(f"Check the renewal date in your account. Your upload says {sub['renewal_date']}; confirm it, and act before then if you want to avoid the next charge.")
    else:
        steps.append("Find the next renewal date in your account (it is not in your records) and act before it.")
    steps.append("Look for 'Change plan' to downgrade." if action == "downgrade" else "Look for 'Cancel subscription' or 'Manage plan' and read each screen before confirming.")
    if (sub.get("category") or "").lower() in ("cloud storage", "productivity"):
        steps.append("Export or download your files and data first.")
    steps += ["Note the date access ends and whether any refund applies.",
              "Save the confirmation email or a screenshot.",
              "Check your next statement to confirm the charge has stopped or changed.",
              "Come back here and record what you did (you set the status yourself)."]
    consequences = ["Access usually continues until the end of the paid period, but this varies by provider.",
                    "Stored data, downloads or saved progress may be removed after a retention period.",
                    "Yearly plans are often non-refundable once started. Check the terms."]
    guidance = "provider_verified" if verified else "generic"
    if verified:
        steps = p.get("steps") or steps
        consequences = p.get("consequences") or consequences
    return {"subscription_id": sub["subscription_id"], "service_name": sub["service_name"], "action": action,
            "guidance_type": guidance,
            "label": (f"Verified guidance for {p['name']} (checked {p.get('verified_on') or 'date not recorded'})" if verified
                      else f"Generic checklist. Provider-specific steps for {sub['service_name']} could not be verified."),
            "official_url": p["official_url"] if verified else None,
            "title": f"How to {verb}: {sub['service_name']}", "steps": steps, "consequences": consequences,
            "status_options": STATUS_OPTIONS, "disclaimer": DISCLAIMER}
