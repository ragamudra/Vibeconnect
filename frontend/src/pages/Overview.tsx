import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import type { Claim, Graph } from "../lib/types";
import { StatusBadge, TypeChip } from "../components/Badges";
import { usePerson } from "./PersonLayout";

const GROUPS: { title: string; types: string[] }[] = [
  { title: "Career & ventures", types: ["WORKED_AT", "FOUNDED", "CO_FOUNDED"] },
  { title: "Books & patents", types: ["AUTHORED", "INVENTED", "PUBLISHED"] },
  { title: "Talks & interviews", types: ["SPOKE_AT", "INTERVIEWED_BY"] },
  { title: "Collaborators & recognition", types: ["COLLABORATED_WITH", "RECEIVED"] },
];

export default function Overview() {
  const { person, refresh } = usePerson();
  const [graph, setGraph] = useState<Graph | null>(null);
  const [claims, setClaims] = useState<{ claims: Claim[]; conflicts: Record<string, string[]> } | null>(null);
  const [msg, setMsg] = useState("");

  useEffect(() => {
    api.get<Graph>(`/api/persons/${person.slug}/graph`).then(setGraph);
    api.get<typeof claims>(`/api/persons/${person.slug}/claims`).then(setClaims);
  }, [person.slug]);

  const names = new Map(graph?.nodes.map((n) => [n.data.id, n.data]) ?? []);
  const rootEdges = graph?.edges.filter((e) => e.data.source === person.root_entity_id) ?? [];
  const s = person.stats;

  async function research() {
    setMsg("Running…");
    try {
      const r = await api.post<{ status: string; reason?: string; sources_added: number }>(`/api/persons/${person.slug}/research`);
      setMsg(r.status === "ok" ? `Collected ${r.sources_added} new sources. Extraction comes in the next release.` : r.reason ?? r.status);
      refresh();
    } catch (e) { setMsg((e as Error).message); }
  }
  async function toggleVisibility() {
    await api.patch(`/api/persons/${person.slug}/visibility`, { visibility: person.visibility === "private" ? "public_demo" : "private" });
    refresh();
  }

  return (
    <main className="page overview">
      {person.summary && <p className="lede">{person.summary}</p>}
      <div className="tiles">
        <Tile n={s.entities} label="Entities" /><Tile n={s.relationships} label="Relationships" />
        <Tile n={s.sources} label="Sources" /><Tile n={s.evidence_unreviewed} label="To review" accent />
      </div>
      <div className="chips">
        {Object.entries(s.entities_by_type).map(([t, n]) => <TypeChip key={t} type={t} count={n} />)}
      </div>

      <div className="cta-row">
        <Link className="btn primary" to="graph">Explore graph</Link>
        <Link className="btn" to="chat">Ask a question</Link>
      </div>

      {s.disputed_claims > 0 && claims && (
        <section className="card">
          <h3>Conflicting information</h3>
          <p className="muted small">Sources disagree. Vibe Connect keeps every version until a reviewer decides.</p>
          {Object.entries(claims.conflicts).map(([key, ids]) => (
            <ul key={key} className="conflict">
              {ids.map((id) => { const c = claims.claims.find((x) => x.id === id)!; return (
                <li key={id}><StatusBadge status={c.status} /> {c.text} <span className="muted small">— {c.evidence[0]?.source.publisher}</span></li>
              ); })}
            </ul>
          ))}
          <Link to="evidence?tab=conflicts" className="small">Review conflicts →</Link>
        </section>
      )}

      <div className="groups">
        {GROUPS.map((g) => {
          const edges = rootEdges.filter((e) => g.types.includes(e.data.type))
            .sort((a, b) => (b.data.start_date ?? "").localeCompare(a.data.start_date ?? ""));
          if (!edges.length) return null;
          return (
            <section key={g.title} className="card">
              <h3>{g.title}</h3>
              <ul className="facts">
                {edges.map((e) => { const t = names.get(e.data.target); return (
                  <li key={e.data.id}>
                    <i style={{ background: `var(--t-${t?.type ?? "Skill"})` }} />
                    <div className="grow"><b>{t?.label}</b>{e.data.label && <span className="muted"> · {e.data.label}</span>}
                      <div className="small muted">{e.data.type.replace(/_/g, " ").toLowerCase()}{e.data.start_date && ` · ${e.data.start_date}`} · {e.data.evidence_count} source{e.data.evidence_count === 1 ? "" : "s"}</div></div>
                    <StatusBadge status={e.data.status} />
                  </li>
                ); })}
              </ul>
            </section>
          );
        })}
      </div>

      {person.can_edit && person.is_owner && (
        <section className="card">
          <h3>Owner controls</h3>
          <div className="row wrap">
            <button className="btn" onClick={research}>Collect public sources</button>
            <button className="btn ghost" onClick={toggleVisibility}>{person.visibility === "private" ? "Publish as public demo" : "Make private"}</button>
          </div>
          {msg && <p className="small muted">{msg}</p>}
        </section>
      )}
      <p className="disclaimer">Built only from publicly available sources. Items marked <em>Unverified</em> have not yet been reviewed by a person. Nothing here is a personality assessment.</p>
    </main>
  );
}

function Tile({ n, label, accent }: { n: number; label: string; accent?: boolean }) {
  return <div className={`tile ${accent ? "accent" : ""}`}><b>{n}</b><span>{label}</span></div>;
}
