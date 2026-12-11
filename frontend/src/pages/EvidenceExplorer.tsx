import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import type { Claim, EvidenceItem, SourceRef } from "../lib/types";
import { StatusBadge } from "../components/Badges";
import EvidenceCard from "../components/EvidenceCard";
import { Loader } from "../components/Loader";
import { usePerson } from "./PersonLayout";

const FILTERS = ["all", "unverified", "verified", "corrected", "rejected"];
const FETCH_LABEL: Record<string, string> = {
  fetched: "page fetched", pasted: "text pasted", not_fetched: "not fetched yet", failed: "fetch failed",
  blocked: "robots.txt blocked", skipped: "not fetched",
};

export default function EvidenceExplorer() {
  const { person, refresh } = usePerson();
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") ?? "evidence";
  const [filter, setFilter] = useState("all");
  const [kind, setKind] = useState("all");
  const [items, setItems] = useState<EvidenceItem[] | null>(null);
  const [claims, setClaims] = useState<{ claims: Claim[]; conflicts: Record<string, string[]> } | null>(null);
  const [sources, setSources] = useState<SourceRef[] | null>(null);

  useEffect(() => {
    const qs = new URLSearchParams();
    if (filter !== "all") qs.set("status", filter);
    if (kind !== "all") qs.set("subject_type", kind);
    setItems(null);
    api.get<EvidenceItem[]>(`/api/persons/${person.slug}/evidence?${qs}`).then(setItems);
  }, [person.slug, filter, kind]);
  const loadClaims = () => api.get<typeof claims>(`/api/persons/${person.slug}/claims`).then(setClaims);
  useEffect(() => { if (tab === "conflicts") loadClaims(); if (tab === "sources") api.get<SourceRef[]>(`/api/persons/${person.slug}/sources`).then(setSources); }, [tab, person.slug]);

  function updated(ev: EvidenceItem) {
    setItems((xs) => xs?.map((x) => (x.id === ev.id ? ev : x)) ?? null);
    refresh();
    if (tab === "conflicts") loadClaims();
  }

  return (
    <main className="page evidence">
      <div className="seg" role="tablist">
        {[["evidence", "Evidence"], ["conflicts", "Conflicts"], ["sources", "Sources"]].map(([k, l]) => (
          <button key={k} role="tab" aria-selected={tab === k} className={tab === k ? "on" : ""} onClick={() => setParams({ tab: k })}>{l}</button>
        ))}
      </div>
      {!person.can_edit && <p className="notice">Read-only. Only the profile owner can approve, reject or correct evidence.</p>}

      {tab === "evidence" && (<>
        <div className="row wrap filters">
          <select value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Status">
            {FILTERS.map((f) => <option key={f} value={f}>{f === "all" ? "All statuses" : f}</option>)}</select>
          <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Subject">
            <option value="all">All subjects</option><option value="entity">Entities</option>
            <option value="relationship">Relationships</option><option value="claim">Claims</option></select>
          {items && <span className="muted small">{items.length} items</span>}
        </div>
        {!items ? <Loader /> : <div className="ev-list">{items.map((ev) =>
          <EvidenceCard key={ev.id} ev={ev} personRef={person.slug} canEdit={person.can_edit} onChange={updated} />)}</div>}
      </>)}

      {tab === "conflicts" && (!claims ? <Loader /> : Object.keys(claims.conflicts).length === 0 ? <p className="muted">No conflicting claims.</p> :
        Object.entries(claims.conflicts).map(([key, ids]) => (
          <section key={key} className="card">
            <h3>{key.replace(/_/g, " ")}</h3>
            <p className="muted small">Sources disagree. Approve the evidence you trust, reject what is wrong. Alternatives stay visible until you decide.</p>
            {ids.map((id) => { const c = claims.claims.find((x) => x.id === id)!; return (
              <div key={id} className="conflict-alt">
                <div className="row"><StatusBadge status={c.status} /><b>{c.text}</b></div>
                {c.evidence.map((ev) => <EvidenceCard key={ev.id} ev={ev} personRef={person.slug} canEdit={person.can_edit} compact onChange={updated} />)}
              </div>
            ); })}
          </section>
        )))}

      {tab === "sources" && (!sources ? <Loader /> : (
        <ul className="sources">{sources.map((s) => (
          <li key={s.id} className="card">
            <a href={s.url} target="_blank" rel="noreferrer noopener"><b>{s.title}</b></a>
            <div className="small muted">{s.publisher || new URL(s.url).hostname} · {s.source_type.replace(/_/g, " ")}{s.published_date ? ` · ${s.published_date}` : ""} · via {s.retrieval_method.replace(/_/g, " ")}</div>
            <div className="row wrap src-st">
              {s.fetch_status && <span className={`badge fetch-${s.fetch_status}`} title={s.fetch_error}>{FETCH_LABEL[s.fetch_status] ?? s.fetch_status}</span>}
              {s.has_text && s.extraction_status && <span className={`badge ext-${s.extraction_status}`}>extraction {s.extraction_status}</span>}
              {s.about_person === "no" && <span className="badge status-rejected">not about this person</span>}
            </div>
            {s.fetch_error && s.fetch_status !== "fetched" && <div className="small muted">{s.fetch_error}</div>}
          </li>))}</ul>
      ))}
    </main>
  );
}
