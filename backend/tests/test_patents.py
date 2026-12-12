"""Patent registry step: identity check, family grouping and storage (fake registry, no network)."""
from conftest import make_person

from app.db import SessionLocal
from app.models import Entity, Evidence, Person, Relationship, Source
from app.providers.patents import BigQueryPatents, PatentRecord, PatentRegistry
from app.services import patents as P

VARIANTS = ["Ines Laure Moreau", "Ines Moreau"]


def rec(num, fam, inventors, assignees, granted=False, title="Ranking support tickets", country="US"):
    return PatentRecord(publication_number=num, family_id=fam, country=country, kind="B2" if granted else "A1",
                        title=title, publication_date="2018-05-01", grant_date="2020-01-07" if granted else None,
                        priority_date="2016-03-02", inventors=inventors, assignees=assignees)


class FakeRegistry(PatentRegistry):
    name = "fake_registry"
    available = True

    def __init__(self, records):
        self.records = records

    def search_inventor(self, variants, refresh=False):
        return list(self.records)


def test_inventor_name_rules():
    assert P.inventor_matches("MOREAU INES LAURE", VARIANTS)
    assert P.inventor_matches("MOREAU L INES", VARIANTS)          # initial of a known name
    assert not P.inventor_matches("MOREAU J INES", VARIANTS)      # different initial
    assert not P.inventor_matches("MOREAU INES KARINE", VARIANTS) # extra unknown name
    assert not P.inventor_matches("MOREAU PAUL", VARIANTS)        # shared surname only
    assert P.inventor_matches("MOREAUX INES LAURE", ["Ines Laure Moreaux", "Ines Moreaux"])
    assert P.inventor_matches("INES LAURE MOREUAX", ["Ines Laure Moreaux"])  # registry spelling slip


def test_org_matching_uses_distinctive_tokens():
    assert P.orgs_match("24/7 CUSTOMER INC", "[24]7.ai")
    assert P.orgs_match("PT GOTO GOJEK TOKOPEDIA TBK", "Gojek")
    assert not P.orgs_match("NORDA TECHNOLOGIES INC", "Vela Technologies")  # generic word only


def test_identity_check_corroboration_and_families():
    records = [
        rec("US-1-B2", "F1", ["MOREAU INES", "DURAND PAUL"], ["NORDA BANK SA"], granted=True),
        rec("WO-1-A1", "F1", ["MOREAU J INES", "DURAND PAUL"], ["NORDA BANK SA"]),   # wrong initial, same family
        rec("US-2-A1", "F2", ["MOREAU INES", "DURAND PAUL"], ["KESTREL LABS"]),       # co-inventor chain
        rec("US-3-A1", "F3", ["MOREAU INES"], ["ORBIT MOTORS"]),                       # namesake? no link
        rec("US-4-A1", "F4", ["MOREAU INES KARINE"], ["NORDA BANK SA"]),               # different person
    ]
    res = P.PatentStepResult()
    fams = P.select_records(records, VARIANTS, ["Norda Bank"], [], res)
    assert set(fams) == {"F1", "F2"}
    assert {r.publication_number for r in fams["F1"]} == {"US-1-B2", "WO-1-A1"}
    assert res.rejected_uncorroborated == 1 and res.rejected_name == 1


def test_individual_applicants_are_not_organisations():
    r = rec("WO-9-A1", "F9", ["MOREAU INES", "DURAND PAUL"], ["DURAND PAUL", "NORDA BANK SA"])
    assert P._real_assignees(r) == ["NORDA BANK SA"]


def test_patent_step_stores_one_node_per_family_with_verbatim_evidence(client):
    owner = "pat-owner"
    pid = make_person(client, owner, "Ines Moreau")
    with SessionLocal() as db:
        person = db.get(Person, pid)
        bank = Entity(person_id=pid, type="Company", name="Norda Bank", attributes={"origin": "seed"})
        db.add(bank)
        db.flush()
        db.add(Relationship(person_id=pid, source_entity_id=person.root_entity_id, target_entity_id=bank.id,
                            type="WORKED_AT", label="Head of Data", confidence=0.8))
        db.commit()
        reg = FakeRegistry([
            rec("US-1-B2", "F1", ["MOREAU INES"], ["NORDA BANK SA"], granted=True),
            rec("EP-1-A1", "F1", ["MOREAU INES"], ["NORDA BANK SA"], country="EP"),
            rec("US-5-A1", "F5", ["MOREAU INES"], ["NORDA BANK SA"], title="Scoring loan applications"),
        ])
        res = P.run_patent_step(db, person, reg, ["Ines Moreau"])
        assert res.families_stored == 2 and res.granted_publications == 1
        patents = db.query(Entity).filter(Entity.person_id == pid, Entity.type == "Patent").all()
        assert len(patents) == 2
        p1 = next(p for p in patents if p.attributes["family_id"] == "F1")
        assert p1.attributes["status"] == "granted" and p1.attributes["countries"] == ["EP", "US"]
        assert {x["number"] for x in p1.attributes["publications"]} == {"US-1-B2", "EP-1-A1"}
        inv = db.query(Relationship).filter(Relationship.person_id == pid, Relationship.type == "INVENTED").all()
        asg = db.query(Relationship).filter(Relationship.person_id == pid, Relationship.type == "ASSIGNED_TO").all()
        assert len(inv) == 2 and len(asg) == 2 and all(a.target_entity_id == bank.id for a in asg)
        assert "NORDA BANK SA" in (db.get(Entity, bank.id).attributes or {}).get("aliases", [])
        # every quote is verbatim in its stored source text
        for ev in db.query(Evidence).filter(Evidence.person_id == pid, Evidence.subject_type == "relationship"):
            src = db.get(Source, ev.source_id)
            assert ev.excerpt in src.content and src.retrieval_method == "patent_registry"
            assert src.extraction_status == "done"  # never sent to the LLM
        # the registry count is a quotable, dated fact in the patent_count slot
        from app.models import Claim
        c = db.query(Claim).filter(Claim.person_id == pid, Claim.conflict_key == "patent_count").one()
        assert "2 patent families (3 publications, of which 1 are granted" in c.text
        ev = db.query(Evidence).filter(Evidence.subject_type == "claim", Evidence.subject_id == c.id).one()
        assert ev.excerpt in db.get(Source, ev.source_id).content
        # re-running is idempotent
        again = P.run_patent_step(db, person, reg, ["Ines Moreau"])
        assert again.patents_created == 0 and again.links_created == 0
        assert db.query(Entity).filter(Entity.person_id == pid, Entity.type == "Patent").count() == 2
        assert db.query(Claim).filter(Claim.person_id == pid, Claim.conflict_key == "patent_count").count() == 1


def test_no_registry_is_a_clean_skip(client):
    with SessionLocal() as db:
        person = db.query(Person).first()
        res = P.run_patent_step(db, person, PatentRegistry(), ["Anyone Here"])
        assert res.families_stored == 0 and "skipped" in res.notes[0]


def test_query_needs_two_name_tokens_and_uses_parameters():
    sql, params = BigQueryPatents.build_query(["Ines Moreau", "Ines"])
    assert "@v0t0" in sql and "Ines" not in sql            # names are parameters, never in the SQL text
    assert [p for p, _ in params] == ["v0t0", "v0t1"]      # the single-token variant is skipped
    try:
        BigQueryPatents.build_query(["Ines"])
        assert False
    except ValueError:
        pass


def test_bigquery_results_are_cached(tmp_path):
    reg = BigQueryPatents("", "proj", 10, cache_dir=tmp_path, client=object())
    cache = reg._cache_file(VARIANTS)
    cache.write_text('{"variants": [], "records": [{"publication_number": "US-1-B2", "family_id": "F1", '
                     '"country": "US", "kind": "B2", "title": "T", "publication_date": null, '
                     '"grant_date": "2020-01-07", "priority_date": null}]}')
    recs = reg.search_inventor(VARIANTS)
    assert reg.last_from_cache and recs[0].granted and recs[0].url.endswith("/US1B2/en")


def test_tests_never_use_the_real_registry():
    from app.providers.patents import NullPatents, get_patent_registry
    assert isinstance(get_patent_registry(), NullPatents)
