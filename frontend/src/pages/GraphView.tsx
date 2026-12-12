import { useEffect, useMemo, useRef, useState } from "react";
import cytoscape, { type Core, type ElementDefinition } from "cytoscape";
import { useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import type { EntityDetail, Graph } from "../lib/types";
import { TYPE_COLORS, typeColor } from "../lib/theme";
import { Confidence, StatusBadge, TypeChip } from "../components/Badges";
import EvidenceCard from "../components/EvidenceCard";
import { Loader } from "../components/Loader";
import { usePerson } from "./PersonLayout";

/** A lens is a readable slice of the graph: the person plus everything reachable from them
 *  by following only these link types outward (e.g. roles -> organisations). Generic for any profile. */
type Lens = { id: string; label: string; edges: string[]; color: string };
const LENSES: Lens[] = [
  { id: "career", label: "Career", color: "#7c8cff",
    edges: ["HELD_ROLE", "AT", "WORKED_AT", "WORKED_WITH", "FOUNDED", "CO_FOUNDED", "BOARD_MEMBER_OF", "ADVISED", "MEMBER_OF", "PART_OF", "RENAMED_TO", "BUILT"] },
  { id: "education", label: "Education & teaching", color: "#4fd1a5", edges: ["STUDIED_AT", "TAUGHT_AT"] },
  { id: "talks", label: "Talks & media", color: "#5aa9ff", edges: ["SPOKE_AT", "APPEARED_IN", "ORGANIZED_BY"] },
  { id: "work", label: "Patents & books", color: "#f2b84b", edges: ["INVENTED", "ASSIGNED_TO", "AUTHORED", "PUBLISHED_BY"] },
  { id: "views", label: "Views", color: "#ff8a65", edges: ["STATED", "ABOUT", "STATED_IN"] },
  { id: "awards", label: "Awards", color: "#ffd54f", edges: ["RECEIVED"] },
  { id: "people", label: "People", color: "#f48fb1", edges: ["COLLABORATED_WITH"] },
];
const TOP_PER_HUB = 3;

type GNode = Graph["nodes"][number];
const SHORT = 30;
const short = (t: string) => (t.length <= SHORT ? t : `${t.slice(0, SHORT).replace(/\s+\S*$/, "")}…`);
const withShort = (n: GNode): ElementDefinition => ({ data: { ...n.data, full: n.data.label, label: n.data.is_root ? n.data.label : short(String(n.data.label)) } });
type GEdge = Graph["edges"][number];

function lensSlice(graph: Graph, lens: Lens, rootId: string) {
  const allowed = new Set(lens.edges);
  const out = new Map<string, GEdge[]>();
  for (const e of graph.edges) {
    if (!allowed.has(e.data.type)) continue;
    (out.get(e.data.source) ?? out.set(e.data.source, []).get(e.data.source)!).push(e);
  }
  const nodes = new Set([rootId]);
  const edges: GEdge[] = [];
  const depth = new Map([[rootId, 0]]);
  const queue = [rootId];
  while (queue.length) {
    const id = queue.shift()!;
    if ((depth.get(id) ?? 0) >= 3) continue;
    for (const e of out.get(id) ?? []) {
      edges.push(e);
      if (!nodes.has(e.data.target)) {
        nodes.add(e.data.target);
        depth.set(e.data.target, (depth.get(id) ?? 0) + 1);
        queue.push(e.data.target);
      }
    }
  }
  return { nodes, edges, depth };
}

export default function GraphView() {
  const { person, refresh } = usePerson();
  const box = useRef<HTMLDivElement>(null);
  const cy = useRef<Core | null>(null);
  const [graph, setGraph] = useState<Graph | null>(null);
  const [params, setParams] = useSearchParams();
  const lensId = params.get("lens") ?? "overview";
  const setLensId = (id: string) => setParams(id === "overview" ? {} : { lens: id }, { replace: true });
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<EntityDetail | null>(null);

  useEffect(() => { api.get<Graph>(`/api/persons/${person.slug}/graph`).then(setGraph); }, [person.slug]);

  const rootId = useMemo(() => graph?.nodes.find((n) => n.data.is_root)?.data.id ?? "", [graph]);
  const byId = useMemo(() => new Map((graph?.nodes ?? []).map((n) => [n.data.id, n] as [string, GNode])), [graph]);
  const slices = useMemo(() => {
    const m = new Map<string, ReturnType<typeof lensSlice>>();
    if (graph && rootId) for (const l of LENSES) m.set(l.id, lensSlice(graph, l, rootId));
    return m;
  }, [graph, rootId]);
  const lensCount = (id: string) => Math.max(0, (slices.get(id)?.nodes.size ?? 1) - 1);
  const lenses = LENSES.filter((l) => lensCount(l.id) > 0);

  // Elements + layout for the current lens.
  const view = useMemo(() => {
    if (!graph || !rootId) return null;
    const root = byId.get(rootId)!;
    if (lensId === "all") {
      return { elements: [...graph.nodes.map(withShort), ...graph.edges] as ElementDefinition[], layout: "all" as const, items: [] as GNode[], notes: new Map<string, string[]>() };
    }
    if (lensId === "overview") {
      const els: ElementDefinition[] = [{ data: { ...root.data, level: 3 } }];
      for (const l of lenses) {
        const s = slices.get(l.id)!;
        const hub = `hub:${l.id}`;
        els.push({ data: { id: hub, label: `${l.label}\n${lensCount(l.id)}`, type: "Hub", hub: l.id, color: l.color, level: 2 } });
        els.push({ data: { id: `${hub}:e`, source: rootId, target: hub, type: "LENS" } });
        const top = [...s.nodes].filter((id) => s.depth.get(id) === 1 && byId.has(id))
          .map((id) => byId.get(id)!).sort((a, b) => (b.data.evidence_count ?? 0) - (a.data.evidence_count ?? 0))
          .slice(0, TOP_PER_HUB);
        for (const n of top) {
          els.push({ data: { ...n.data, id: `${l.id}:${n.data.id}`, ref: n.data.id, level: 1 } });
          els.push({ data: { id: `${hub}:${n.data.id}`, source: hub, target: `${l.id}:${n.data.id}`, type: "LENS" } });
        }
      }
      return { elements: els, layout: "overview" as const, items: [] as GNode[], notes: new Map<string, string[]>() };
    }
    const s = slices.get(lensId);
    if (!s) return null;
    const nodes = [...s.nodes].map((id) => byId.get(id)).filter(Boolean) as GNode[];
    const els = nodes.map((n) => { const e = withShort(n); (e.data as Record<string, unknown>).level = 10 - (s.depth.get(n.data.id) ?? 0); return e; });
    const items = nodes.filter((n) => !n.data.is_root)
      .sort((a, b) => a.data.type.localeCompare(b.data.type) || String(a.data.label).localeCompare(String(b.data.label)));
    // Link details from the person (talk title, role dates) shown under each item in the list.
    const notes = new Map<string, string[]>();
    for (const e of s.edges) {
      if (e.data.source !== rootId) continue;
      const sd = e.data.start_date, ed = e.data.end_date;
      const span = sd ? ` (${sd}${ed && ed !== sd ? `–${ed}` : ""})` : "";
      const note = `${e.data.label ?? ""}${span}`.trim();
      if (note) notes.set(e.data.target, [...(notes.get(e.data.target) ?? []), note]);
    }
    return { elements: [...els, ...s.edges] as ElementDefinition[], layout: "lens" as const, items, notes };
  }, [graph, rootId, lensId, slices, byId]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!view || !box.current) return;
    const big = view.elements.length > 120;
    const inst = cytoscape({
      container: box.current,
      elements: view.elements,
      minZoom: 0.15, maxZoom: 3, wheelSensitivity: 0.3,
      style: [
        { selector: "node", style: {
          "background-color": (n: cytoscape.NodeSingular) => typeColor(n.data("type")),
          label: "data(label)", color: "#e8eaf2", "font-size": big ? 11 : 13, "text-valign": "bottom", "text-margin-y": 6,
          "text-wrap": "wrap", "text-max-width": "120px",
          width: (n: cytoscape.NodeSingular) => 16 + Math.min(n.data("evidence_count") ?? 0, 12) * 1.6,
          height: (n: cytoscape.NodeSingular) => 16 + Math.min(n.data("evidence_count") ?? 0, 12) * 1.6,
          "border-width": 2, "border-color": "#0b0d14", "min-zoomed-font-size": big ? 12 : 0,
          "text-outline-color": "#0b0d14", "text-outline-width": 2,
        } },
        { selector: "node[?is_root]", style: { width: 58, height: 58, "font-size": 14, "font-weight": "bold", "border-color": "#fff", "border-width": 3, "min-zoomed-font-size": 0 } },
        { selector: 'node[type = "Hub"]', style: {
          "background-color": "data(color)", shape: "round-rectangle", width: 150, height: 54, "text-valign": "center",
          "text-margin-y": 0, "font-size": 13, "font-weight": "bold", color: "#0b0d14", "text-outline-width": 0,
          "border-color": "#0b0d14", "min-zoomed-font-size": 0 } },
        { selector: 'node[status = "unverified"]', style: { "background-opacity": 0.8 } },
        { selector: 'node[status = "disputed"]', style: { "border-color": "#ffb547", "border-style": "dashed", "border-width": 3 } },
        { selector: "edge", style: {
          width: (e: cytoscape.EdgeSingular) => 1 + 1.5 * (e.data("confidence") ?? 0.5), "line-color": "#39405a",
          "curve-style": "bezier", "target-arrow-shape": "triangle", "target-arrow-color": "#39405a", "arrow-scale": 0.6,
          "font-size": 9, color: "#c8ccdb", "text-rotation": "autorotate", "min-zoomed-font-size": 8,
          "text-background-color": "#0b0d14", "text-background-opacity": 0.85, "text-background-padding": "2px",
        } },
        { selector: 'edge[type = "LENS"]', style: { "line-color": "#2a3048", "target-arrow-shape": "none", width: 2 } },
        { selector: 'edge[status = "unverified"]', style: { "line-style": "dashed" } },
        { selector: ".faded", style: { opacity: 0.1 } },
        { selector: ".hl", style: { "line-color": "#8b7cff", "target-arrow-color": "#8b7cff",
          label: (e: cytoscape.EdgeSingular) => e.data("label") || String(e.data("type") ?? "").replace(/_/g, " ").toLowerCase() } },
        { selector: "node:selected", style: { "border-color": "#fff", "border-width": 4 } },
        { selector: "node.focus", style: { label: "data(full)", "text-max-width": "260px", "font-size": 12, "z-index": 99, "border-color": "#fff", "border-width": 4 } },
      ],
      layout: { name: "preset" },
    });
    const layout = view.layout === "all"
      ? { name: "cose", animate: false, nodeRepulsion: () => 90000, idealEdgeLength: () => 150, nodeOverlap: 40, gravity: 0.25, numIter: 2500, padding: 30 }
      : view.layout === "overview"
        ? { name: "concentric", concentric: (n: cytoscape.NodeSingular) => n.data("level") ?? 0, levelWidth: () => 1, minNodeSpacing: 40, animate: false, padding: 30 }
        : { name: "cose", animate: false, randomize: false, nodeRepulsion: () => 260000, idealEdgeLength: () => 110,
            edgeElasticity: () => 80, nodeOverlap: 60, gravity: 0.35, numIter: 3000, padding: 40,
            nodeDimensionsIncludeLabels: true };
    inst.layout(layout as cytoscape.LayoutOptions).run();
    inst.fit(undefined, 30);
    // Open at a readable zoom centred on the person; "Fit" still shows everything.
    const readable = view.layout === "lens" ? 0.85 : 0;
    if (inst.zoom() < readable) inst.zoom({ level: readable, position: inst.getElementById(rootId).position() });
    if (readable) inst.center(inst.getElementById(rootId));
    inst.on("tap", "node", (e) => {
      const d = e.target.data();
      if (d.hub) { setLensId(d.hub); setSelected(null); return; }
      setSelected(d.ref ?? d.id);
    });
    inst.on("tap", (e) => { if (e.target === inst) setSelected(null); });
    cy.current = inst;
    return () => inst.destroy();
  }, [view, rootId]);

  // Type filters, search and selection highlight.
  useEffect(() => {
    const c = cy.current; if (!c) return;
    c.batch(() => {
      c.nodes().forEach((n) => {
        const off = hidden.has(n.data("type")) && !n.data("is_root") && n.data("type") !== "Hub";
        n.style("display", off ? "none" : "element");
      });
      c.elements().removeClass("faded hl focus");
      const q = query.trim().toLowerCase();
      if (q) {
        const match = c.nodes().filter((n) => String(n.data("label") ?? "").toLowerCase().includes(q));
        c.elements().not(match.closedNeighborhood()).addClass("faded");
      }
      if (selected) {
        const n = c.nodes().filter((x) => (x.data("ref") ?? x.id()) === selected);
        c.elements().not(n.closedNeighborhood()).addClass("faded");
        n.connectedEdges().addClass("hl");
        n.addClass("focus");
      }
    });
  }, [hidden, query, selected, view]);

  useEffect(() => {
    setDetail(null);
    if (selected) api.get<EntityDetail>(`/api/persons/${person.slug}/entities/${selected}`).then(setDetail);
  }, [selected, person.slug]);

  const types = useMemo(() => {
    const t = new Map<string, number>();
    for (const el of view?.elements ?? []) {
      const d = el.data as { type?: string; source?: string; is_root?: boolean };
      if (d.source || d.is_root || !d.type || d.type === "Hub") continue;
      t.set(d.type, (t.get(d.type) ?? 0) + 1);
    }
    return [...t.entries()].filter(([k]) => k in TYPE_COLORS || k === "Role");
  }, [view]);
  const toggle = (t: string) => { const s = new Set(hidden); s.has(t) ? s.delete(t) : s.add(t); setHidden(s); };
  const total = (graph?.nodes.length ?? 1) - 1;

  return (
    <main className="graph-page">
      <div className="lens-tabs scroll-x" role="tablist" aria-label="Graph views">
        <button role="tab" aria-selected={lensId === "overview"} className={lensId === "overview" ? "on" : ""} onClick={() => { setLensId("overview"); setSelected(null); }}>Overview</button>
        {lenses.map((l) => (
          <button key={l.id} role="tab" aria-selected={lensId === l.id} className={lensId === l.id ? "on" : ""}
            onClick={() => { setLensId(l.id); setSelected(null); }}>
            <i style={{ background: l.color }} />{l.label} <em>{lensCount(l.id)}</em>
          </button>
        ))}
        <button role="tab" aria-selected={lensId === "all"} className={lensId === "all" ? "on" : ""} onClick={() => { setLensId("all"); setSelected(null); }}>Everything <em>{total}</em></button>
      </div>
      <div className="graph-tools">
        {lensId !== "overview" && <input type="search" placeholder="Search this view…" value={query} onChange={(e) => setQuery(e.target.value)} />}
        {lensId !== "overview" && (
          <div className="chips scroll-x">
            {types.map(([t, n]) => <TypeChip key={t} type={t} count={n} active={!hidden.has(t)} onClick={() => toggle(t)} />)}
          </div>
        )}
      </div>
      {lensId === "overview" && graph && (
        <div className="lens-cards">
          {lenses.map((l) => {
            const sl = slices.get(l.id)!;
            const top = [...sl.nodes].filter((id) => sl.depth.get(id) === 1 && byId.has(id)).map((id) => byId.get(id)!)
              .sort((a, b) => (b.data.evidence_count ?? 0) - (a.data.evidence_count ?? 0)).slice(0, 5);
            return (
              <section key={l.id} className="lens-card" style={{ borderTopColor: l.color }}>
                <header><h3>{l.label}</h3><b>{lensCount(l.id)}</b></header>
                <ul>{top.map((n) => <li key={n.data.id}><button className="link" onClick={() => { setLensId(l.id); setSelected(n.data.id); }}>
                  <i style={{ background: typeColor(n.data.type) }} />{String(n.data.label).length > 90 ? `${String(n.data.label).slice(0, 88)}…` : n.data.label}</button></li>)}</ul>
                <button className="btn sm" onClick={() => setLensId(l.id)}>Open {l.label.toLowerCase()} →</button>
              </section>
            );
          })}
        </div>
      )}
      <div className={`graph-wrap ${lensId === "overview" ? "hidden" : ""} ${view?.items.length ? "with-list" : ""}`}>
        {!graph && <Loader label="Building graph" />}
        <div ref={box} className="graph-canvas" aria-label="Knowledge graph" />
        <div className="graph-legend small muted">
          {lensId === "overview" ? "Click a box to open that view · click a dot for its evidence"
            : "Click a dot for details and sources · dashed = unverified · orange border = disputed · bigger = more evidence"}
        </div>
        <button className="btn sm fit" onClick={() => cy.current?.fit(undefined, 30)}>Fit</button>
        {view && view.items.length > 0 && (
          <aside className="lens-list" aria-label="Items in this view">
            {[...new Set(view.items.map((n) => n.data.type))].map((t) => {
              const group = view.items.filter((n) => n.data.type === t);
              return (
                <div key={t}><h4><i style={{ background: typeColor(t) }} />{t} <em>{group.length}</em></h4>
                  <ul>{group.map((n) => {
                    const d = n.data as GNode["data"] & { start_date?: string; end_date?: string };
                    const span = d.start_date || d.end_date ? ` · ${d.start_date ?? "?"}–${d.end_date ?? ""}` : "";
                    const extra = d.type === "Role" ? [] : (view.notes.get(d.id) ?? []);
                    return <li key={d.id} className={selected === d.id ? "on" : ""}><button className="link" onClick={() => setSelected(d.id)}>{d.label}</button>
                      <span className="muted small">{span}{d.status !== "unverified" ? ` · ${d.status}` : ""}</span>
                      {extra.map((x, i) => <div key={i} className="note small">{x}</div>)}</li>;
                  })}</ul></div>
              );
            })}
          </aside>
        )}
      </div>

      {selected && (
        <aside className="sheet" aria-label="Entity details">
          <button className="sheet-close" onClick={() => setSelected(null)} aria-label="Close">✕</button>
          {!detail ? <Loader /> : (
            <>
              <div className="row"><TypeChip type={detail.entity.type} /><StatusBadge status={detail.entity.status} /><Confidence value={detail.entity.confidence} /></div>
              <h3>{detail.entity.name}</h3>
              {detail.entity.description && <p className="muted">{detail.entity.description}</p>}
              {Object.entries(detail.entity.attributes).filter(([k]) => !["is_root", "origin", "publications", "aliases"].includes(k)).length > 0 && (
                <dl className="attrs">{Object.entries(detail.entity.attributes).filter(([k]) => !["is_root", "origin", "publications", "aliases"].includes(k)).map(([k, v]) => (
                  <div key={k}><dt>{k.replace(/_/g, " ")}</dt><dd>{Array.isArray(v) ? v.join(", ") : String(v)}</dd></div>))}</dl>
              )}
              {Array.isArray(detail.entity.attributes.publications) && (
                <><h4>Publications ({(detail.entity.attributes.publications as unknown[]).length})</h4>
                  <ul className="pubs small">{(detail.entity.attributes.publications as { number: string; status: string; publication_date?: string }[]).map((p) => (
                    <li key={p.number}><a href={`https://patents.google.com/patent/${p.number.replace(/-/g, "")}/en`} target="_blank" rel="noreferrer">{p.number}</a> · {p.status}{p.publication_date ? ` · ${p.publication_date}` : ""}</li>))}</ul></>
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
