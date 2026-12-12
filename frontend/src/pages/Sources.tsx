import { useEffect, useMemo, useState } from "react";
import { api } from "../lib/api";
import type { SourceRef } from "../lib/types";
import { Loader } from "../components/Loader";
import { usePerson } from "./PersonLayout";

/** Read-only list of the public sources a profile is built from. */
export default function Sources() {
  const { person } = usePerson();
  const [rows, setRows] = useState<SourceRef[] | null>(null);
  const [q, setQ] = useState("");
  useEffect(() => { api.get<SourceRef[]>(`/api/persons/${person.slug}/sources`).then(setRows); }, [person.slug]);
  const shown = useMemo(() => (rows ?? [])
    .filter((s) => s.about_person !== "no" && s.url)
    .filter((s) => !q || `${s.title} ${s.publisher} ${s.url}`.toLowerCase().includes(q.toLowerCase()))
    .sort((a, b) => (b.published_date ?? "").localeCompare(a.published_date ?? "")), [rows, q]);
  if (!rows) return <main className="page"><Loader /></main>;
  return (
    <main className="page">
      <p className="muted small">Everything on this profile comes from these {shown.length} public sources: articles, talks, videos, podcasts and patent records. Nothing else is used.</p>
      <input placeholder="Filter sources…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Filter sources" />
      <ul className="source-list">
        {shown.map((s) => (
          <li key={s.id}>
            <a href={s.url} target="_blank" rel="noreferrer noopener">{s.title || s.url}</a>
            <div className="small muted">{[s.publisher, s.published_date].filter(Boolean).join(" · ")}</div>
          </li>
        ))}
      </ul>
    </main>
  );
}
