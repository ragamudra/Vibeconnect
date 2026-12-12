from app.services.verification import verify_sections

CITE = [{"id": "e1", "subject_type": "claim", "status": "unverified"}]


def _sec(kind, text, **kw):
    return {"kind": kind, "text": text, "citations": CITE, **kw}


def test_diagnosis_filter_covers_interpretations_for_every_question_type():
    for qtype in ("temporal", "predictive", "factual"):
        out, warnings = verify_sections([
            _sec("ai_interpretation", "Interpretation: her shift suggests an introverted personality type."),
            _sec("ai_interpretation", "Interpretation: her stated topics moved from methods to enterprise AI."),
        ], question_type=qtype)
        assert [s["text"] for s in out] == ["Interpretation: her stated topics moved from methods to enterprise AI."]
        assert any("personality-diagnosis" in w for w in warnings)


def test_diagnosis_filter_checks_prediction_assumptions_and_uncertainty():
    out, _ = verify_sections([
        _sec("prediction", "She may start another venture.", assumptions=["She is an extrovert"],
             uncertainty="Low"),
        _sec("prediction", "She may keep speaking on agentic AI.", assumptions=["Past talks continue"],
             uncertainty="Low; ADHD-style focus shifts"),
        _sec("prediction", "She may write a third book.", assumptions=["She wrote two"], uncertainty="Low"),
    ], question_type="predictive")
    assert [s["text"] for s in out] == ["She may write a third book."]


def test_sourced_facts_are_not_filtered_outside_fit_questions():
    # A reported claim quoting a source (e.g. a patent title) is not the model diagnosing anyone.
    out, _ = verify_sections([_sec("reported_claim", "Named inventor on a patent for detecting bipolar disorder signals.")],
                             question_type="factual")
    assert len(out) == 1
