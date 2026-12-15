import { useEffect, useRef, useState, type FormEvent } from "react";
import { api } from "../lib/api";
import { newChat, sendQuestion, useChat } from "../lib/chatStore";
import type { AnswerSection, ChatAnswer } from "../lib/types";
import { KindBadge, StatusBadge } from "../components/Badges";
import { usePerson } from "./PersonLayout";
import ChatReply from "../components/ChatReply";

export default function Chat() {
  const { person } = usePerson();
  const first = person.display_name.split(" ")[0];
  // Conversation state lives in lib/chatStore (this browser only), so it survives leaving this tab.
  const { msgs, busy, error: err } = useChat(person.slug);
  const [q, setQ] = useState("");
  const end = useRef<HTMLDivElement>(null);
  // Audit view: the labelled, section-by-section answer (moves to the admin area later).
  const audit = new URLSearchParams(window.location.search).has("audit");
  const input = useRef<HTMLInputElement>(null);

  // Suggested questions come from the server, which has their answers ready (instant, no model call).
  const [suggestions, setSuggestions] = useState<string[]>([]);
  useEffect(() => {
    let live = true;
    api.get<{ questions: string[] }>(`/api/persons/${person.slug}/chat/starters`)
      .then((r) => { if (live) setSuggestions(r.questions); }).catch(() => {});
    return () => { live = false; };
  }, [person.slug]);

  useEffect(() => { end.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [msgs, busy]);

  async function send(question: string) {
    if (!question.trim() || busy) return;
    setQ("");
    await sendQuestion(person.slug, question);
    input.current?.focus();
  }
  const submit = (e: FormEvent) => { e.preventDefault(); send(q); };
  const last = msgs[msgs.length - 1];

  return (
    <main className="chat-page">
      <div className="chat-log" aria-live="polite">
        {msgs.length === 0 && (
          <div className="chat-empty">
            <h3>Ask about {first}</h3>
            <p className="muted small">Answers come only from public sources about {first}. Every statement links to its source; opinions are never invented, and arguments or predictions are clearly marked.</p>
            <div className="suggest">{suggestions.map((s) => <button key={s} className="chip" onClick={() => send(s)}>{s}</button>)}</div>
          </div>
        )}
        {msgs.map((m, i) => m.role === "user"
          ? <div key={i} className="bubble user">{m.content}</div>
          : audit ? <Answer key={i} a={m.answer!} /> : <ChatReply key={i} a={m.answer!} />)}
        {!busy && last?.role === "assistant" && (last.answer?.follow_ups?.length ?? 0) > 0 && (
          <div className="follow-ups">{last.answer!.follow_ups!.map((f) =>
            <button key={f} className="chip" onClick={() => send(f)}>{f}</button>)}</div>
        )}
        {busy && last?.role === "user" && <div className="bubble bot typing"><span /><span /><span /></div>}
        {!busy && last?.role === "user" && (
          <div className="interrupted small muted">
            {err || "This answer was interrupted."}{" "}
            <button className="btn sm" onClick={() => sendQuestion(person.slug, last.content, true)}>Ask again</button>
          </div>)}
        <div ref={end} />
      </div>
      <p className="chat-notice small muted">Questions and answers are saved to improve this site. Please don't share personal information.</p>
      <form className="chat-input" onSubmit={submit}>
        {msgs.length > 0 && <button type="button" className="btn ghost sm" disabled={busy} title="Start a new conversation"
          onClick={() => { newChat(person.slug); input.current?.focus(); }}>New chat</button>}
        <input ref={input} autoFocus value={q} onChange={(e) => setQ(e.target.value)} placeholder={`Ask about ${first}…`} aria-label="Question" maxLength={1000} />
        <button className="btn primary" disabled={busy || q.trim().length < 2}>Ask</button>
      </form>
    </main>
  );
}

function Answer({ a }: { a: ChatAnswer }) {
  return (
    <div className="bubble bot">
      <div className="answer-meta small muted">{a.question_type} question · {a.mode === "llm" ? "LLM-assisted, verified" : "retrieval only"}</div>
      {a.sections.map((s, i) => <Section key={i} s={s} />)}
      {a.warnings?.length > 0 && <p className="small muted">Verifier removed {a.warnings.length} uncited statement(s).</p>}
    </div>
  );
}

function Section({ s }: { s: AnswerSection }) {
  const [open, setOpen] = useState(false);
  return (
    <div className={`ans ans-${s.kind} ${s.conflict ? "ans-conflict" : ""}`}>
      <div className="row"><KindBadge kind={s.kind} />{s.conflict && <span className="badge status-disputed">Conflict</span>}</div>
      <p className={s.kind === "simulated_argument" ? "argtext" : undefined}>{s.kind === "source_excerpt" ? `“${s.text}”` : s.text}</p>
      {s.assumptions && s.assumptions.length > 0 && (
        <div className="assume small"><b>Assumptions</b><ul>{s.assumptions.map((a) => <li key={a}>{a}</li>)}</ul></div>
      )}
      {s.uncertainty && <p className="small assume"><b>Uncertainty:</b> {s.uncertainty}</p>}
      {s.citations.length > 0 && (
        <>
          <button className="cite-toggle" onClick={() => setOpen(!open)} aria-expanded={open}>
            {s.citations.length} source{s.citations.length > 1 ? "s" : ""} {open ? "▴" : "▾"}
          </button>
          {open && <ol className="cites">{s.citations.map((c) => (
            <li key={c.id}>
              <a href={c.source.url} target="_blank" rel="noreferrer noopener">{c.source.title}</a>
              <span className="muted small"> {c.source.publisher}{c.source.published_date ? ` · ${c.source.published_date}` : ""}</span>
              <div className="small">{c.excerpt_is_verbatim ? `“${c.excerpt.length > 400 ? c.excerpt.slice(0, 400) + "…" : c.excerpt}”` : c.excerpt} <StatusBadge status={c.status} /></div>
            </li>))}</ol>}
        </>
      )}
    </div>
  );
}
