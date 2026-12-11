import { useEffect, useMemo, useRef, useState } from "react";
import cytoscape, { type Core } from "cytoscape";
import { api } from "../lib/api";
import type { EntityDetail, Graph } from "../lib/types";
import { TYPE_COLORS, typeColor } from "../lib/theme";
import { Confidence, StatusBadge, TypeChip } from "../components/Badges";
import EvidenceCard from "../components/EvidenceCard";
import { Loader } from "../components/Loader";
import { usePerson } from "./PersonLayout";

export default function GraphView() {
  const { person, refresh } = usePerson();
  const box = useRef<HTMLDivElement>(null);
  const cy = useRef<Core | null>(null);
  const [graph, setGraph] = useState<Graph | null>(null);
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<EntityDetail | null>(null);

  useEffect(() => { api.get<Graph>(`/api/persons/${person.slug}/graph`).then(setGraph); }, [person.slug]);

  useEffect(() => {
    if (!graph || !box.current) return;
    const inst = cytoscape({
      container: box.current,
      elements: [...graph.nodes, ...graph.edges],
      minZoom: 0.2, maxZoom: 3, wheelSensitivity: 0.3,
      style: [
        { selector: "node", style: {
          "background-color": (n: cytoscape.NodeSingular) => typeColor(n.data("type")),
          label: "data(label)", color: "#e8eaf2", "font-size": 10, "text-valign": "bottom", "text-margin-y": 5,
          "text-wrap": "ellipsis", "text-max-width": "110px", width: 22, height: 22,
          "border-width": 2, "border-color": "#0b0d14", "min-zoomed-font-size": 7,
          "text-outline-color": "#0b0d14", "text-outline-width": 2,
        } },
        { selector: "node[?is_root]", style: { width: 46, height: 46, "font-size": 13, "font-weight": "bold", "border-color": "#fff", "border-width": 3 } },
        { selector: 'node[status = "unverified"]', style: { "background-opacity": 0.75 } },
        { selector: 'node[status = "disputed"]', style: { "border-color": "#ffb547", "border-style": "dashed" } },
        { selector: "edge", style: {
          width: (e: cytoscape.EdgeSingular) => 1 + 2 * e.data("confidence"), "line-color": "#39405a",
          "curve-style": "bezier", "target-arrow-shape": "triangle", "target-arrow-color": "#39405a", "arrow-scale": 0.7,
          "font-size": 8, color: "#c8ccdb", "text-rotation": "autorotate", "min-zoomed-font-size": 9,
          "text-background-color": "#0b0d14", "text-background-opacity": 0.8, "text-background-padding": "2px",
        } },
        { selector: 'edge[status = "unverified"]', style: { "line-style": "dashed" } },
        { selector: ".faded", style: { opacity: 0.12 } },
        { selector: ".hl", style: { "line-color": "#8b7cff", "target-arrow-color": "#8b7cff", label: "data(type)" } },
        { selector: "node:selected", style: { "border-color": "#fff", "border-width": 4 } },
      ],
      layout: { name: "cose", animate: false, nodeRepulsion: () => 40000, idealEdgeLength: () => 120, nodeOverlap: 20, gravity: 0.6, numIter: 1500, padding: 24 } as cytoscape.LayoutOptions,
    });
    inst.on("tap", "node", (e) => setSelected(e.target.id()));
    inst.on("tap", (e) => { if (e.target === inst) setSelected(null); });
    cy.current = inst;
    return () => inst.destroy();
  }, [graph]);

  // Filters + search highlight
  useEffect(() => {
    const c = cy.current; if (!c) return;
    c.batch(() => {
      c.nodes().forEach((n) => { n.style("display", hidden.has(n.data("type")) && !n.data("is_root") ? "none" : "element"); });
      c.elements().removeClass("faded hl");
      const q = query.trim().toLowerCase();
      if (q) {
        const match = c.nodes().filter((n) => n.data("label").toLowerCase().includes(q));
        c.elements().not(match.closedNeighborhood()).addClass("faded");
      }
      if (selected) {
        const n = c.getElementById(selected);
        c.elements().not(n.closedNeighborhood()).addClass("faded");
        n.connectedEdges().addClass("hl");
      }
    });
  }, [hidden, query, selected, graph]);

  useEffect(() => {
    setDetail(null);
    if (selected) api.get<EntityDetail>(`/api/persons/${person.slug}/entities/${selected}`).then(setDetail);
  }, [selected, person.slug]);

  const types = useMemo(() => Object.keys(graph?.stats.by_type ?? {}).filter((t) => t in TYPE_COLORS), [graph]);
  const toggle = (t: string) => { const s = new Set(hidden); s.has(t) ? s.delete(t) : s.add(t); setHidden(s); };

  return (
    <main className="graph-page">
      <div className="graph-tools">
        <input type="search" placeholder="Search nodes…" value={query} onChange={(e) => setQuery(e.target.value)} />
        <div className="chips scroll-x">
          {types.map((t) => <TypeChip key={t} type={t} count={graph?.stats.by_type[t]} active={!hidden.has(t)} onClick={() => toggle(t)} />)}
        </div>
      </div>
      <div className="graph-wrap">
        {!graph && <Loader label="Building graph" />}
        <div ref={box} className="graph-canvas" aria-label="Knowledge graph" />
        <div className="graph-legend small muted">Dashed = unverified · orange border = disputed · thicker = higher confidence</div>
        <button className="btn sm fit" onClick={() => cy.current?.fit(undefined, 30)}>Fit</button>
      </div>

      {selected && (
        <aside className="sheet" aria-label="Entity details">
          <button className="sheet-close" onClick={() => setSelected(null)} aria-label="Close">✕</button>
          {!detail ? <Loader /> : (
            <>
              <div className="row"><TypeChip type={detail.entity.type} /><StatusBadge status={detail.entity.status} /><Confidence value={detail.entity.confidence} /></div>
              <h3>{detail.entity.name}</h3>
              {detail.entity.description && <p className="muted">{detail.entity.description}</p>}
              {Object.entries(detail.entity.attributes).filter(([k]) => k !== "is_root").length > 0 && (
                <dl className="attrs">{Object.entries(detail.entity.attributes).filter(([k]) => k !== "is_root").map(([k, v]) => (
                  <div key={k}><dt>{k}</dt><dd>{Array.isArray(v) ? v.join(", ") : String(v)}</dd></div>))}</dl>
              )}
              {detail.relationships.length > 0 && <>
                <h4>Connections</h4>
                <ul className="rels">
                  {detail.relationships.map((r) => {
                    const other = r.source.id === detail.entity.id ? r.target : r.source;
                    return (
                      <li key={r.id}>
                        <button className="link" onClick={() => setSelected(other.id)}>
                          <span className="rtype">{r.target.id === detail.entity.id ? "← " : ""}{r.type.replace(/_/g, " ")}{r.target.id === detail.entity.id ? "" : " →"}</span> {other.name}{r.label && <span className="muted"> · {r.label}</span>}
                        </button>
                        <StatusBadge status={r.status} />
                        {r.evidence.map((ev) => <EvidenceCard key={ev.id} ev={ev} personRef={person.slug} canEdit={person.can_edit} compact onChange={() => { refresh(); setSelected(selected); }} />)}
                      </li>
                    );
                  })}
                </ul>
              </>}
              {detail.evidence.length > 0 && <><h4>Evidence for this entity</h4>
                {detail.evidence.map((ev) => <EvidenceCard key={ev.id} ev={ev} personRef={person.slug} canEdit={person.can_edit} compact />)}</>}
              {detail.claims.length > 0 && <><h4>Claims</h4>
                {detail.claims.map((c) => <div key={c.id} className="claim"><StatusBadge status={c.status} /> {c.text}</div>)}</>}
            </>
          )}
        </aside>
      )}
    </main>
  );
}
