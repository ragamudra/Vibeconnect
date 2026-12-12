import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import type { Claim, Graph } from "../lib/types";
import { StatusBadge, TypeChip } from "../components/Badges";
import ResearchPanel from "../components/ResearchPanel";
import { usePerson } from "./PersonLayout";

const GROUPS: { title: string; types: string[] }[] = [
  { title: "Career & ventures", types: ["WORKED_AT", "FOUNDED", "CO_FOUNDED"] },
  { title: "Books & patents", types: ["AUTHORED", "INVENTED", "PUBLISHED"] },
  { title: "Talks & interviews", types: ["SPOKE_AT", "INTERVIEWED_BY"] },
  { title: "Stated views", types: ["EXPRESSED_OPINION_ON"] },
  { title: "Teaching & associations", types: ["TAUGHT_AT", "STUDIED_AT", "MEMBER_OF", "ADVISED"] },
  { title: "Collaborators & recognition", types: ["COLLABORATED_WITH", "RECEIVED"] },
];

export default function Overview() {
  const { person, refresh } = usePerson();
  const [graph, setGraph] = useState<Graph | null>(null);
  const [claims, setClaims] = useState<{ claims: Claim[]; conflicts: Record<string, string[]> } | null>(null);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    api.get<Graph>(`/api/persons/${person.slug}/graph`).then(setGraph);
    api.get<typeof claims>(`/api/persons/${person.slug}/claims`).then(setClaims);
  }, [person.slug, tick]);
  const onResearchDone = useCallback(() => { setTick((t) => t + 1); refresh(); }, [refresh]);

  const names = new Map(graph?.nodes.map((n) => [n.data.id, n.data]) ?? []);
  const rootEdges = graph?.edges.filter((e) => e.data.source === person.root_entity_id) ?? [];
  const s = person.stats;

  async function toggleVisibility() {
    await api.patch(`/api/persons/${person.slug}/visibility`, { visibility: person.visibility === "private" ? "public_demo" : "private" });
    refresh();
  }

  return (
    <main className="page overview">
      {person.summary && <p className="lede">{person.summary}</p>}
      <div className="tiles">
        <Tile n={s.entities} label="Entities" /><Tile n={s.relationships} label="Relationships" />
        <Tile n={s.sources} label="Sources" />{person.is_admin && <Tile n={s.evidence_unreviewed} label="To review" accent />}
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
          <p className="muted small">Sources disagree. Every version is shown until a reviewer checks the sources.</p>
          {Object.entries(claims.conflicts).map(([key, ids]) => (
            <Conflict key={key} title={key.split(":").pop()!.replace(/_/g, " ")}
              items={ids.map((id) => claims.claims.find((x) => x.id === id)!).filter(Boolean)} />
          ))}
          {person.is_admin && <Link to={`/admin/p/${person.slug}`} className="small">Review conflicts →</Link>}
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

      {person.can_edit && !person.is_admin && <ResearchPanel personRef={person.slug} onFinished={onResearchDone} />}
      {person.is_owner && !person.is_admin && (
        <section className="card">
          <h3>Visibility</h3>
          <p className="small muted">{person.visibility === "private" ? "Only you can see this profile." : "Anyone can view this demo profile."}</p>
          <button className="btn ghost sm" onClick={toggleVisibility}>{person.visibility === "private" ? "Publish as public demo" : "Make private"}</button>
        </section>
      )}
      <p className="disclaimer">Built only from publicly available sources. Items marked <em>Unverified</em> have not yet been reviewed by a person. Nothing here is a personality assessment.</p>
    </main>
  );
}

/** One disagreement: the registry/official value first, then a few versions; the rest on demand. */
function Conflict({ title, items }: { title: string; items: Claim[] }) {
  const [all, setAll] = useState(false);
  const sorted = [...items].sort((a, b) => Number(b.evidence[0]?.source.url?.includes("patents.google") ?? 0) - Number(a.evidence[0]?.source.url?.includes("patents.google") ?? 0));
  const shown = all ? sorted : sorted.slice(0, 3);
  return (
    <div className="conflict-group">
      <b className="small">{title.charAt(0).toUpperCase() + title.slice(1)}</b> <span className="muted small">· {items.length} versions</span>
      <ul className="conflict">
        {shown.map((c) => <li key={c.id}><StatusBadge status={c.status} /> {c.text} <span className="muted small">— {c.evidence[0]?.source.publisher || c.evidence[0]?.source.title}</span></li>)}
      </ul>
      {items.length > 3 && <button className="link small muted" onClick={() => setAll(!all)}>{all ? "Show fewer" : `Show all ${items.length}`}</button>}
    </div>
  );
}

function Tile({ n, label, accent }: { n: number; label: string; accent?: boolean }) {
  return <div className={`tile ${accent ? "accent" : ""}`}><b>{n}</b><span>{label}</span></div>;
}
