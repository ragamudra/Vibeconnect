"""Answer verification.

Rules enforced on every chat answer (LLM or retrieval) before it is returned:
* Section kinds are restricted to the known set.
* documented_fact / reported_claim / source_excerpt / ai_interpretation must cite
  at least one source; uncited ones are dropped with a warning.
* A documented_fact whose citations are all unreviewed is downgraded to
  reported_claim (machine-read sources are not yet "documented").
* predictions must state assumptions and uncertainty and cite evidence.
* For opinion questions, statements must rest on the person's own words
  (an opinion quote or a source passage), not on graph facts alone.
* No personality diagnoses: checked on every section of relationship / working-style
  answers, and on interpretations and predictions for all other question types.
"""
from __future__ import annotations

import re

FACTUAL_KINDS = {"documented_fact", "reported_claim", "source_excerpt"}
CITED_KINDS = FACTUAL_KINDS | {"ai_interpretation", "prediction", "simulated_argument"}
ALLOWED_KINDS = CITED_KINDS | {"notice"}

DIAGNOSIS = re.compile(
    r"\b(mbti|myers.?briggs|enneagram|big five|ocean model|introvert\w*|extrovert\w*|extravert\w*|narcissis\w*|"
    r"neurotic\w*|psychopath\w*|sociopath\w*|adhd|autis\w*|bipolar|disorder|personality type|"
    r"insecure|emotionally unstable|type a personality|type b personality)\b", re.I)


_QUOTED = re.compile(r"[\"“”]([^\"“”]{8,})[\"“”]")


def _fold(s: str) -> str:
    s = (s or "").replace("’", "'").replace("‘", "'")
    return re.sub(r"\s+", " ", s).strip().lower()


def quotes_are_verbatim(text: str, cites: list[dict]) -> bool:
    """Every quoted span in generated text must appear word for word in the cited evidence."""
    pool = _fold(" ".join(str(c.get("excerpt", "")) for c in cites))
    return all(_fold(q).strip(" .,") in pool for q in _QUOTED.findall(text))


def verify_sections(sections: list[dict], *, question_type: str = "factual") -> tuple[list[dict], list[str]]:
    out, warnings = [], []
    for s in sections:
        kind = s.get("kind")
        text = str(s.get("text", "")).strip()
        cites = s.get("citations") or []
        if kind not in ALLOWED_KINDS or not text:
            warnings.append(f"Dropped section with invalid kind/text {kind!r}")
            continue
        if kind in CITED_KINDS and not cites:
            warnings.append(f"Dropped uncited statement: {text[:80]}")
            continue
        if kind == "prediction" and (not s.get("assumptions") or not str(s.get("uncertainty", "")).strip()):
            warnings.append(f"Dropped prediction without assumptions/uncertainty: {text[:80]}")
            continue
        if question_type == "argument" and kind in CITED_KINDS:
            if not any(c.get("subject_type") == "passage" or c.get("is_opinion") for c in cites):
                warnings.append(f"Dropped argument not grounded in the person's own words: {text[:80]}")
                continue
            if not quotes_are_verbatim(text, cites):
                warnings.append(f"Dropped argument with a quote that is not their exact words: {text[:80]}")
                continue
        if question_type == "opinion" and kind in FACTUAL_KINDS | {"ai_interpretation"} and not any(
                c.get("subject_type") == "passage" or c.get("is_opinion") for c in cites):
            warnings.append(f"Dropped opinion statement not grounded in the person's own words: {text[:80]}")
            continue
        # Fit/working-style answers are checked in full; for every other question type the
        # model's own interpretations and predictions about the person are checked too.
        judged = question_type in ("relationship", "argument") or kind in ("ai_interpretation", "prediction")
        if judged and DIAGNOSIS.search(" ".join([text, *(s.get("assumptions") or []),
                                                  str(s.get("uncertainty", ""))])):
            warnings.append(f"Dropped personality-diagnosis language: {text[:80]}")
            continue
        if kind == "documented_fact" and not any(c.get("status") in ("verified", "corrected") for c in cites):
            s = {**s, "kind": "reported_claim"}
        out.append({**s, "text": text})
    return out, warnings
