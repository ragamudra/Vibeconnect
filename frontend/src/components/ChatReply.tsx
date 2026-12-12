import React, { useMemo, useState, type ReactNode } from "react";
import type { AnswerSection, ChatAnswer, EvidenceItem } from "../lib/types";
import { StatusBadge } from "./Badges";

/** One cited source (an article, video, patent record), numbered in order of first use in the reply. */
interface SourceRef { n: number; url: string; title: string; publisher: string; date: string | null; quotes: EvidenceItem[] }

const PROSE = new Set(["documented_fact", "reported_claim", "ai_interpretation", "notice"]);

function numberSources(sections: AnswerSection[]) {
  const byKey = new Map<string, SourceRef>();
  for (const s of sections) for (const c of s.citations) {
    const key = c.source?.url || c.source?.title || c.id;
    let ref = byKey.get(key);
    if (!ref) {
      ref = { n: byKey.size + 1, url: c.source?.url ?? "", title: c.source?.title || c.source?.url || "Source",
              publisher: c.source?.publisher ?? "", date: c.source?.published_date ?? null, quotes: [] };
      byKey.set(key, ref);
    }
    if (!ref.quotes.some((q) => q.id === c.id)) ref.quotes.push(c);
  }
  const refsOf = (s: AnswerSection) => {
    const seen = new Set<number>();
    return s.citations.map((c) => byKey.get(c.source?.url || c.source?.title || c.id)!)
      .filter((r) => !seen.has(r.n) && (seen.add(r.n), true));
  };
  return { all: [...byKey.values()], refsOf };
}

/** A conversational reply: sections flow as paragraphs with small numbered source markers. */
export default function ChatReply({ a }: { a: ChatAnswer }) {
  const { all, refsOf } = useMemo(() => numberSources(a.sections), [a.sections]);
  const [open, setOpen] = useState<number[]>([]);
  const toggle = (ns: number[]) => setOpen((cur) => (cur.length === ns.length && ns.every((n) => cur.includes(n)) ? [] : ns));

  // No numbers in the text: a cited sentence is tappable and opens its sources below the reply.
  const [picked, setPicked] = useState<AnswerSection | null>(null);
  const pick = (s: AnswerSection) => {
    const ns = refsOf(s).map((r) => r.n);
    if (!ns.length) return;
    const same = picked === s;
    setPicked(same ? null : s);
    setOpen(same ? [] : ns);
  };
  const cited = (s: AnswerSection) => refsOf(s).length > 0;
  const clickable = (s: AnswerSection) => cited(s) ? {
    role: "button", tabIndex: 0, title: "Show sources",
    className: `cited ${picked === s ? "on" : ""}`,
    onClick: () => pick(s),
    onKeyDown: (e: React.KeyboardEvent) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(s); } },
  } : {};
  const sentence = (s: AnswerSection, key: number) => (
    <span key={key} className={s.kind === "notice" ? "gap" : undefined}>
      <span {...clickable(s)}>{s.text}</span>
      {s.kind === "ai_interpretation" && <span className="tag" title="A synthesis by AI across the cited sources, not a stated fact">AI reading</span>}
      {s.conflict && <span className="tag warn" title="Sources give different versions; tap to see each">sources differ</span>}
      {" "}
    </span>
  );

  // Group consecutive prose sections into paragraphs; arguments, predictions and quotes stand on their own.
  const blocks: ReactNode[] = [];
  let para: AnswerSection[] = [];
  const flush = () => {
    if (para.length) blocks.push(<p key={`p${blocks.length}`} className="reply-p">{para.map(sentence)}</p>);
    para = [];
  };
  a.sections.forEach((s, i) => {
    if (a.question_type === "argument" && s.kind === "notice" && i === 0) {
      flush();
      blocks.push(<div key={`l${i}`} className="reply-label">{s.text}</div>);
    } else if (PROSE.has(s.kind)) {
      if (para.length && (para.length >= 3 || (s.kind === "notice") !== (para[para.length - 1].kind === "notice"))) flush();
      para.push(s);
    } else {
      flush();
      if (s.kind === "simulated_argument") {
        const paras = s.text.split(/\n\s*\n/).filter(Boolean);
        blocks.push(<div key={`a${i}`} className="reply-arg">{paras.map((t, j) =>
          <p key={j}><span {...clickable(s)}>{t}</span></p>)}</div>);
      } else if (s.kind === "source_excerpt") {
        blocks.push(<blockquote key={`q${i}`} className="reply-quote"><span {...clickable(s)}>“{s.text}”</span></blockquote>);
      } else if (s.kind === "prediction") {
        blocks.push(<div key={`f${i}`} className="reply-pred">
          <span className="tag warn">Possibility</span> <span {...clickable(s)}>{s.text}</span>
          {(s.assumptions?.length || s.uncertainty) && <div className="small muted">
            {s.assumptions?.length ? <>Assumes: {s.assumptions.join("; ")}. </> : null}{s.uncertainty}</div>}
        </div>);
      } else {
        para.push(s);
      }
    }
  });
  flush();

  const cards = all.filter((r) => open.includes(r.n));
  return (
    <div className="bubble bot reply">
      {blocks}
      {cards.length > 0 && <div className="src-cards">{cards.map((r) => <SourceCard key={r.n} r={r} />)}</div>}
      {all.length > 0 && (
        <button className="src-all" onClick={() => { setPicked(null); toggle(open.length === all.length ? [] : all.map((r) => r.n)); }}>
          {open.length === all.length ? "Hide sources"
            : `${all.length} source${all.length > 1 ? "s" : ""} · tap a sentence to see where it comes from`}
        </button>
      )}
    </div>
  );
}

function SourceCard({ r }: { r: SourceRef }) {
  return (
    <div className="src-card">
      <div><span className="mark static">{r.n}</span>{" "}
        {r.url ? <a href={r.url} target="_blank" rel="noreferrer noopener">{r.title}</a> : r.title}
        <span className="muted small"> {r.publisher}{r.date ? ` · ${r.date}` : ""}</span></div>
      {r.quotes.slice(0, 3).map((q) => (
        <div key={q.id} className="small src-quote">
          {q.excerpt_is_verbatim ? `“${q.excerpt.length > 320 ? q.excerpt.slice(0, 320) + "…" : q.excerpt}”` : q.excerpt}{" "}
          <StatusBadge status={q.status} />
        </div>
      ))}
      {r.quotes.length > 3 && <div className="small muted">+{r.quotes.length - 3} more passages from this source</div>}
    </div>
  );
}
