"""Answer verification.

Rules enforced on every chat answer before it is returned:
* documented_fact / reported_claim sections MUST cite at least one source;
  uncited ones are dropped (and a warning is returned).
* a documented_fact whose citations are all unreviewed is downgraded to
  reported_claim.
* predictions and interpretations must be labelled as such (kind is kept).
"""
from __future__ import annotations

FACTUAL_KINDS = {"documented_fact", "reported_claim"}
ALLOWED_KINDS = FACTUAL_KINDS | {"ai_interpretation", "prediction", "notice"}


def verify_sections(sections: list[dict]) -> tuple[list[dict], list[str]]:
    out, warnings = [], []
    for s in sections:
        kind = s.get("kind")
        if kind not in ALLOWED_KINDS:
            warnings.append(f"Dropped section with unknown kind {kind!r}")
            continue
        cites = s.get("citations") or []
        if kind in FACTUAL_KINDS and not cites:
            warnings.append(f"Dropped uncited statement: {s.get('text', '')[:80]}")
            continue
        if kind == "documented_fact" and not any(c.get("status") in ("verified", "corrected") for c in cites):
            s = {**s, "kind": "reported_claim"}
        out.append(s)
    return out, warnings
