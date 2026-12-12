import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../lib/api";
import type { IdentitySearchResult, PersonSummary } from "../lib/types";
import { ErrorBox } from "../components/Loader";

export default function Home({ create = false }: { create?: boolean }) {
  const nav = useNavigate();
  const [persons, setPersons] = useState<PersonSummary[] | null>(null);
  // Creating a profile costs money: only admins (or everyone, with open sign-up) see the search box.
  const [canCreate, setCanCreate] = useState(create);
  useEffect(() => { api.get<{ can_create: boolean }>("/api/identity/providers").then((r) => setCanCreate(create || r.can_create)).catch(() => {}); }, [create]);
  const [form, setForm] = useState({ name: "", linkedin_url: "", location: "", organisation: "" });
  const [more, setMore] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  useEffect(() => { api.get<PersonSummary[]>("/api/persons").then(setPersons).catch((e) => setErr(e.message)); }, []);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setErr("");
    const input = form.name.trim();
    const body = { ...form };
    // One box accepts a name or a LinkedIn URL.
    if (/linkedin\.com\/in\//i.test(input)) { body.linkedin_url = input; body.name = ""; }
    if (!body.name && !body.linkedin_url) { setErr("Enter a full name or a LinkedIn profile URL."); return; }
    setBusy(true);
    try {
      const r = await api.post<IdentitySearchResult>("/api/identity/search", body);
      sessionStorage.setItem(`vc_search_${r.search_id}`, JSON.stringify(r));
      nav(`/identify/${r.search_id}`);
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }

  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) => setForm({ ...form, [k]: e.target.value });

  return (
    <main className="page home">
      <section className="hero">
        <p className="eyebrow">Personal intelligence · Knowledge graph</p>
        <h1>See the public story behind a professional — <span className="grad">with the receipts.</span></h1>
        <p className="lede">Vibe Connect turns public information about a person into an evidence-backed knowledge graph you can explore and question. Every fact links to its source.</p>
        {!canCreate && persons && persons.length > 0 && (
          <div className="search card">
            <label className="small muted" htmlFor="pick">Choose a profile to explore</label>
            <select id="pick" defaultValue="" onChange={(e) => e.target.value && nav(`/p/${e.target.value}`)}>
              <option value="" disabled>Select a person…</option>
              {persons.map((p) => <option key={p.id} value={p.slug}>{p.display_name}{p.headline ? ` · ${p.headline}` : ""}</option>)}
            </select>
          </div>
        )}
        {canCreate && <form className="search card" onSubmit={submit}>
          <label className="sr-only" htmlFor="q">Full name or LinkedIn URL</label>
          <input id="q" autoComplete="off" placeholder="Full name or linkedin.com/in/… URL" value={form.name} onChange={set("name")} />
          {more && (
            <div className="grid2">
              <input placeholder="Organisation (optional)" value={form.organisation} onChange={set("organisation")} />
              <input placeholder="Location (optional)" value={form.location} onChange={set("location")} />
            </div>
          )}
          <div className="row">
            <button type="button" className="btn ghost sm" onClick={() => setMore(!more)}>{more ? "Fewer options" : "+ Organisation / location"}</button>
            <button className="btn primary" disabled={busy}>{busy ? "Searching…" : "Find identity"}</button>
          </div>
        </form>}
        {err && <ErrorBox message={err} />}
      </section>

      <section>
        <h2 className="section-title">Profiles</h2>
        {!persons ? <p className="muted">Loading…</p> : persons.length === 0 ? <p className="muted">No profiles yet.</p> : (
          <div className="cards">
            {persons.map((p) => (
              <Link key={p.id} to={`/p/${p.slug}`} className="card person-card">
                <div className="avatar">{p.display_name.split(" ").map((w) => w[0]).slice(0, 2).join("")}</div>
                <div className="grow">
                  <div className="row-between">
                    <h3>{p.display_name}</h3>
                    {canCreate && <span className={`badge vis-${p.visibility}`}>{p.visibility === "public_demo" ? "Published" : "Private"}</span>}
                  </div>
                  <p className="muted">{p.headline}</p>
                  <p className="small muted">{p.stats.entities} entities · {p.stats.relationships} links · {p.stats.sources} sources</p>
                </div>
              </Link>
            ))}
          </div>
        )}
      </section>

      <section className="how">
        {(canCreate
          ? [["1", "Find", "Search by name or LinkedIn URL."], ["2", "Confirm", "Pick the right person from evidence-backed candidates. Nothing is merged automatically."],
             ["3", "Research", "Run research, review in the admin panel, then publish."]]
          : [["1", "Choose", "Pick a profile from the list."], ["2", "Explore", "See their career, talks, patents and views as a graph."],
             ["3", "Ask", "Chat about them. Every answer links to its public source."]]).map(([n, t, d]) => (
          <div key={n} className="step"><b>{n}</b><div><h4>{t}</h4><p className="muted small">{d}</p></div></div>
        ))}
      </section>
    </main>
  );
}
