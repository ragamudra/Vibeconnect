import { useState } from "react";
import { api } from "../lib/api";
import type { EvidenceItem } from "../lib/types";
import { Confidence, StatusBadge } from "./Badges";

function host(url: string) {
  try { return new URL(url).hostname.replace(/^www\./, ""); } catch { return url; }
}

export default function EvidenceCard({ ev, personRef, canEdit, onChange, compact }: {
  ev: EvidenceItem; personRef: string; canEdit?: boolean; onChange?: (e: EvidenceItem) => void; compact?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(ev.excerpt);
  const [err, setErr] = useState("");

  async function act(action: string, extra: Record<string, unknown> = {}) {
    setBusy(true); setErr("");
    try {
      const out = await api.post<EvidenceItem>(`/api/persons/${personRef}/evidence/${ev.id}/review`, { action, ...extra });
      onChange?.(out);
      setEditing(false);
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }

  return (
    <article className={`ev ${compact ? "ev-compact" : ""}`}>
      {ev.subject_label && <div className="ev-subject">{ev.subject_label}</div>}
      <a className="ev-source" href={ev.source.url} target="_blank" rel="noreferrer noopener">
        <span className="ev-title">{ev.source.title || host(ev.source.url)}</span>
        <span className="ev-meta">{ev.source.publisher || host(ev.source.url)}{ev.source.published_date ? ` · ${ev.source.published_date}` : ""} ↗</span>
      </a>
      {editing ? (
        <textarea value={draft} onChange={(e) => setDraft(e.target.value)} rows={3} />
      ) : ev.excerpt ? (
        <p className="ev-excerpt">{ev.excerpt_is_verbatim ? `“${ev.excerpt}”` : ev.excerpt}
          {!ev.excerpt_is_verbatim && <span className="muted"> (paraphrase)</span>}</p>
      ) : null}
      <div className="ev-row">
        <StatusBadge status={ev.status} />
        <Confidence value={ev.confidence} />
      </div>
      {ev.reviewer_note && <p className="muted small">Note: {ev.reviewer_note}</p>}
      {canEdit && (
        <div className="ev-actions">
          {editing ? (
            <>
              <button className="btn sm" disabled={busy || !draft.trim()} onClick={() => act("correct", { corrected_excerpt: draft })}>Save correction</button>
              <button className="btn sm ghost" onClick={() => { setEditing(false); setDraft(ev.excerpt); }}>Cancel</button>
            </>
          ) : (
            <>
              <button className="btn sm ok" disabled={busy || ev.status === "verified"} onClick={() => act("approve")}>Approve</button>
              <button className="btn sm bad" disabled={busy || ev.status === "rejected"} onClick={() => act("reject")}>Reject</button>
              <button className="btn sm ghost" disabled={busy} onClick={() => setEditing(true)}>Correct</button>
              {ev.status !== "unverified" && <button className="btn sm ghost" disabled={busy} onClick={() => act("reset")}>Reset</button>}
            </>
          )}
        </div>
      )}
      {err && <p className="error small">{err}</p>}
    </article>
  );
}
