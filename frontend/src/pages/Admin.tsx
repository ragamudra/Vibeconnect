import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, adminKey, clearAdminKey, setAdminKey } from "../lib/api";
import type { AdminProfile, PersonSummary } from "../lib/types";
import { usd } from "../lib/format";
import { ErrorBox, Loader } from "../components/Loader";
import ResearchPanel from "../components/ResearchPanel";

/** Sign-in gate: the key is checked by the server and kept only for this browser tab. */
export function AdminGate({ children }: { children: React.ReactNode }) {
  const [ok, setOk] = useState<boolean | null>(adminKey() ? null : false);
  const [key, setKey] = useState("");
  const [err, setErr] = useState("");
  const [remember, setRemember] = useState(true);
  useEffect(() => {
    if (!adminKey()) return;
    api.get("/api/admin/check").then(() => setOk(true)).catch(() => { clearAdminKey(); setOk(false); });
  }, []);
  async function submit(e: FormEvent) {
    e.preventDefault(); setErr("");
    // Accept the key alone or the whole line copied from .env (ADMIN_KEY=..., with or without quotes).
    setAdminKey(key.trim().replace(/^ADMIN_KEY\s*=\s*/, "").replace(/^["']|["']$/g, "").trim(), remember);
    try { await api.get("/api/admin/check"); setOk(true); window.dispatchEvent(new Event("vc-admin")); }
    catch { clearAdminKey(); setErr("That key is not valid."); }
  }
  if (ok === null) return <main className="page"><Loader /></main>;
  if (!ok) return (
    <main className="page narrow">
      <form className="card" onSubmit={submit}>
        <h2>Admin sign-in</h2>
        <p className="muted small">Enter the admin key from the server's .env file (ADMIN_KEY).</p>
        <input type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} placeholder="Admin key" aria-label="Admin key" />
        <label className="small muted" style={{ display: "flex", gap: 6, alignItems: "center", marginTop: 8 }}>
          <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} style={{ width: "auto" }} />
          Remember on this computer (until you sign out)
        </label>
        {err && <p className="error small">{err}</p>}
        <div className="row" style={{ marginTop: 10 }}><button className="btn primary" disabled={!key.trim()}>Sign in</button></div>
      </form>
    </main>
  );
  return <>{children}</>;
}

export default function AdminHome() {
  const nav = useNavigate();
  const [data, setData] = useState<{ profiles: AdminProfile[]; total_usd: number } | null>(null);
  const [err, setErr] = useState("");
  const load = useCallback(() => { api.get<typeof data>("/api/admin/profiles").then(setData).catch((e) => setErr(e.message)); }, []);
  useEffect(load, [load]);

  async function publish(p: AdminProfile) {
    await api.patch(`/api/persons/${p.slug}/visibility`, { visibility: p.visibility === "private" ? "public_demo" : "private" });
    load();
  }
  async function research(p: AdminProfile) {
    await api.post(`/api/persons/${p.slug}/research`);
    nav(`/admin/p/${p.slug}`);
  }
  function signOut() { clearAdminKey(); window.dispatchEvent(new Event("vc-admin")); nav("/"); }

  if (err) return <main className="page"><ErrorBox message={err} /></main>;
  if (!data) return <main className="page"><Loader /></main>;
  return (
    <main className="page admin">
      <div className="row-between">
        <h2>Admin</h2>
        <div className="row"><Link className="btn primary sm" to="/new">+ New profile</Link><button className="btn ghost sm" onClick={signOut}>Sign out</button></div>
      </div>
      <p className="muted small">Total spend across all profiles: <b>{usd(data.total_usd)}</b> (research + chat, estimated from list prices).</p>
      <div className="admin-list">
        {data.profiles.map((p) => (
          <section key={p.id} className="card admin-row">
            <div className="row-between">
              <div>
                <h3><Link to={`/p/${p.slug}`}>{p.display_name}</Link></h3>
                <p className="muted small">{p.headline}</p>
              </div>
              <span className={`badge vis-${p.visibility}`}>{p.visibility === "public_demo" ? "Published" : "Private"}</span>
            </div>
            <div className="admin-stats small">
              <span><b>{p.stats.sources}</b> sources</span>
              <span><b>{p.stats.entities}</b> nodes · <b>{p.stats.relationships}</b> links</span>
              <span><b>{p.evidence.verified + p.evidence.corrected}</b> reviewed · <b>{p.evidence.unverified}</b> not yet</span>
              <span>Research <b>{usd(p.research_cost?.usd ?? 0)}</b>{p.research_cost ? ` · ${p.research_cost.runs} run${p.research_cost.runs === 1 ? "" : "s"}` : ""}</span>
              <span title={p.chat.store === "upstash" ? "Counted on the published site" : "Counted on this computer only"}>
                Chat <b>{usd(p.chat.usd)}</b> · {p.chat.questions} questions in {p.chat.days} days ({p.chat.questions_today} today)
                {p.chat.store !== "upstash" && <span className="muted"> · this computer only</span>}</span>
              <span>Total <b>{usd(p.total_usd)}</b></span>
              {p.last_job && <span className="muted">Last research: {p.last_job.status}{p.last_job.finished_at ? ` · ${p.last_job.finished_at.slice(0, 10)}` : ""}</span>}
            </div>
            <div className="row wrap">
              <Link className="btn sm" to={`/admin/p/${p.slug}`}>Manage</Link>
              <button className="btn sm" onClick={() => research(p)}>Run research</button>
              <button className="btn sm ghost" onClick={() => publish(p)}>{p.visibility === "private" ? "Publish" : "Unpublish"}</button>
            </div>
          </section>
        ))}
      </div>
    </main>
  );
}

interface NameVariants { display_name: string; aliases: string[]; searched_as: string[];
  suggestions: { name: string; sources: number; origin: string }[] }

/** One page per profile: name variations used to search, research, publish. */
export function AdminPerson() {
  const { ref = "" } = useParams();
  const [person, setPerson] = useState<PersonSummary | null>(null);
  const [nv, setNv] = useState<NameVariants | null>(null);
  const [aliases, setAliases] = useState<string[]>([]);
  const [add, setAdd] = useState("");
  const [saved, setSaved] = useState(true);
  const [err, setErr] = useState("");
  const refresh = useCallback(() => {
    api.get<PersonSummary>(`/api/persons/${ref}`).then(setPerson).catch((e) => setErr(e.message));
    api.get<NameVariants>(`/api/admin/persons/${ref}/name-variants`).then((r) => { setNv(r); setAliases(r.aliases); setSaved(true); });
  }, [ref]);
  useEffect(refresh, [refresh]);

  const change = (next: string[]) => { setAliases(next); setSaved(false); };
  const addName = (n: string) => { const v = n.trim(); if (v && !aliases.some((a) => a.toLowerCase() === v.toLowerCase())) change([...aliases, v]); setAdd(""); };
  async function save() {
    const r = await api.put<NameVariants>(`/api/admin/persons/${ref}/aliases`, { aliases });
    setNv(r); setAliases(r.aliases); setSaved(true);
  }
  async function publish() {
    if (!person) return;
    await api.patch(`/api/persons/${person.slug}/visibility`, { visibility: person.visibility === "private" ? "public_demo" : "private" });
    refresh();
  }

  if (err) return <main className="page"><ErrorBox message={err} /></main>;
  if (!person || !nv) return <main className="page"><Loader /></main>;
  return (
    <main className="page admin">
      <p className="small muted"><Link to="/admin">← Admin</Link></p>
      <div className="row-between">
        <div><h2>{person.display_name}</h2><p className="muted small">{person.headline}</p></div>
        <span className={`badge vis-${person.visibility}`}>{person.visibility === "public_demo" ? "Published" : "Private"}</span>
      </div>

      <section className="card">
        <h3>1 · Name variations</h3>
        <p className="small muted">Research searches the web and the patent registry with each of these. Add the spellings people actually
          use (initials, surname first, the form on patents); other variants are only searched together with a known employer, so
          namesakes are not mixed in.</p>
        <div className="chips">
          <span className="chip"><b>{nv.display_name}</b></span>
          {aliases.map((a) => <span key={a} className="chip">{a}<button className="chip-x" aria-label={`Remove ${a}`} onClick={() => change(aliases.filter((x) => x !== a))}>×</button></span>)}
        </div>
        <form className="row" onSubmit={(e) => { e.preventDefault(); addName(add); }}>
          <input value={add} onChange={(e) => setAdd(e.target.value)} placeholder="Add a name variation…" aria-label="Add a name variation" />
          <button className="btn sm" disabled={!add.trim()}>Add</button>
        </form>
        {nv.suggestions.filter((s) => !aliases.some((a) => a.toLowerCase() === s.name.toLowerCase())).length > 0 && <>
          <p className="small muted" style={{ marginTop: 12 }}>Suggestions (tap to add):</p>
          <div className="chips">{nv.suggestions.filter((s) => !aliases.some((a) => a.toLowerCase() === s.name.toLowerCase())).map((s) => (
            <button key={s.name} className="chip" onClick={() => addName(s.name)} title={s.origin}>
              + {s.name} <em>{s.sources ? `${s.sources} source${s.sources === 1 ? "" : "s"}` : "suggested"}</em></button>))}</div>
        </>}
        <div className="row" style={{ marginTop: 10 }}>
          <button className="btn primary sm" disabled={saved} onClick={save}>{saved ? "Saved" : "Save name variations"}</button>
          <span className="small muted">Searched as: {nv.searched_as.join(" · ")}</span>
        </div>
      </section>

      <section className="card">
        <h3>2 · Research</h3>
        <p className="small muted">Finds and reads public sources, builds the graph, then looks up patents. Run it again after changing the names.</p>
        <ResearchPanel personRef={person.slug} onFinished={refresh} />
      </section>

      <section className="card">
        <h3>3 · Publish</h3>
        <p className="small muted">{person.visibility === "private" ? "Only admins can see this profile." : "Visitors can choose this profile, explore the graph and chat."}</p>
        <div className="row"><button className="btn sm" onClick={publish}>{person.visibility === "private" ? "Publish" : "Unpublish"}</button>
          <Link className="btn ghost sm" to={`/p/${person.slug}`}>View public page</Link></div>
      </section>
    </main>
  );
}
