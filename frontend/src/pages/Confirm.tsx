import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, adminKey } from "../lib/api";
import type { Candidate, IdentitySearchResult } from "../lib/types";
import { Confidence } from "../components/Badges";
import { ErrorBox } from "../components/Loader";

const KIND_TEXT: Record<Candidate["kind"], string> = {
  existing_profile: "Existing profile", linkedin: "LinkedIn (you supplied)", web_result: "Web result",
};

export default function Confirm() {
  const { searchId = "" } = useParams();
  const nav = useNavigate();
  const data = useMemo<IdentitySearchResult | null>(() => {
    const raw = sessionStorage.getItem(`vc_search_${searchId}`);
    return raw ? JSON.parse(raw) : null;
  }, [searchId]);
  const [selected, setSelected] = useState<string>("");
  const [extra, setExtra] = useState<Set<string>>(new Set());
  const [name, setName] = useState(data?.query.effective_name ? titleCase(data.query.effective_name) : "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  if (!data) return <main className="page"><ErrorBox message="This search has expired." /> <Link to="/">Start a new search</Link></main>;
  const chosen = data.candidates.find((c) => c.id === selected);

  async function confirm() {
    if (!chosen) return;
    setBusy(true); setErr("");
    try {
      const r = await api.post<{ slug: string }>("/api/identity/confirm", {
        search_id: data!.search_id, candidate_id: chosen.id, display_name: chosen.kind === "existing_profile" ? null : name,
        extra_evidence_candidate_ids: [...extra].filter((id) => id !== chosen.id),
      });
      // Admins go straight to the profile's admin page: check name variations, then run research.
      nav(adminKey() ? `/admin/p/${r.slug}` : `/p/${r.slug}`);
    } catch (e) { setErr((e as Error).message); setBusy(false); }
  }

  function toggleExtra(id: string) {
    const s = new Set(extra); s.has(id) ? s.delete(id) : s.add(id); setExtra(s);
  }

  return (
    <main className="page confirm">
      <Link to="/" className="back">← New search</Link>
      <h1>Who do you mean?</h1>
      <p className="muted">Results for <b>{data.query.effective_name}</b>{data.query.organisation && <> · {data.query.organisation}</>}{data.query.location && <> · {data.query.location}</>}. Pick the correct identity. Vibe Connect never merges identities without your confirmation.</p>

      {!data.query.search_available && (
        <div className="notice">Web search is not configured on this server (set <code>SEARCH_PROVIDER</code> and <code>SEARCH_API_KEY</code>). Only existing profiles and any LinkedIn URL you entered are shown.</div>
      )}
      {data.query.ambiguous && (
        <div className="notice warn">Several candidates score similarly. They may be different people. Check the evidence carefully before confirming.</div>
      )}

      {data.candidates.length === 0 ? (
        <div className="card"><p>No candidates found.</p><p className="muted small">Try adding an organisation or location, or paste a LinkedIn profile URL.</p></div>
      ) : (
        <div className="cands" role="radiogroup">
          {data.candidates.map((c) => (
            <div key={c.id} className={`card cand ${selected === c.id ? "sel" : ""}`} role="radio" aria-checked={selected === c.id}
              tabIndex={0} onClick={() => setSelected(c.id)} onKeyDown={(e) => e.key === "Enter" && setSelected(c.id)}>
              <div className="row-between">
                <span className="badge">{KIND_TEXT[c.kind]}</span>
                <Confidence value={c.score} />
              </div>
              <h3>{c.display_name}</h3>
              {c.headline && <p className="muted">{c.headline}</p>}
              <ul className="reasons">{c.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
              {c.evidence.map((e) => (
                <a key={e.url} href={e.url} target="_blank" rel="noreferrer noopener" className="cand-ev" onClick={(ev) => ev.stopPropagation()}>
                  <b>{e.title}</b>{e.snippet && <span>{e.snippet}</span>}
                </a>
              ))}
              {selected && selected !== c.id && c.kind !== "existing_profile" && chosen?.kind !== "existing_profile" && (
                <label className="extra" onClick={(e) => e.stopPropagation()}>
                  <input type="checkbox" checked={extra.has(c.id)} onChange={() => toggleExtra(c.id)} /> Also about the same person — attach as evidence
                </label>
              )}
            </div>
          ))}
        </div>
      )}

      <div className="sticky-cta">
        {chosen && chosen.kind !== "existing_profile" && (
          <input aria-label="Display name" value={name} onChange={(e) => setName(e.target.value)} placeholder="Display name" />
        )}
        <button className="btn primary block" disabled={!chosen || busy || (chosen.kind !== "existing_profile" && !name.trim())} onClick={confirm}>
          {!chosen ? "Select a candidate" : chosen.kind === "existing_profile" ? "Open this profile" : busy ? "Creating…" : "Confirm identity & create private profile"}
        </button>
        {err && <ErrorBox message={err} />}
      </div>
    </main>
  );
}

function titleCase(s: string) { return s.replace(/\b\w/g, (c) => c.toUpperCase()); }
