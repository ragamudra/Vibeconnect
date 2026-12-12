import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api } from "../lib/api";
import type { Health, JobCost, ProfileCost, ResearchJob } from "../lib/types";
import { usd } from "../lib/format";
import { ErrorBox } from "./Loader";

const STAGES = ["collect", "fetch", "index", "extract"];
const COUNT_LABELS: Record<string, string> = {
  sources_found: "sources found", fetched: "pages fetched", chunks_indexed: "passages indexed",
  relationships_created: "new links", entities_created: "new entities", claims_created: "new claims",
  opinions_created: "stated views", evidence_added: "evidence items", dropped_items: "ungrounded items dropped",
  fetch_failed: "fetch failures", fetch_blocked: "blocked by robots.txt", fetch_skipped: "skipped",
  search_queries: "searches", results_skipped: "results skipped (LinkedIn, videos)",
  provider_text: "pages with search-provider text", provider_text_filled: "unreadable pages filled",
  fetch_provider_text: "used search-provider text", llm_calls: "LLM calls",
  llm_input_tokens: "LLM input tokens", llm_output_tokens: "LLM output tokens",
  llm_cache_read_input_tokens: "cache-read tokens", llm_cache_creation_input_tokens: "cache-write tokens",
  patent_bytes_scanned: "bytes scanned (patents)", youtube_api_calls: "YouTube lookups",
  patent_families_stored: "patent families", patent_publications: "patent publications",
  fetched_wayback: "pages from the Internet Archive",
};

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).split(",", 2)[1] ?? "");
    r.onerror = () => reject(new Error("Could not read the file"));
    r.readAsDataURL(file);
  });
}

export default function ResearchPanel({ personRef, onFinished }: { personRef: string; onFinished: () => void }) {
  const [health, setHealth] = useState<Health | null>(null);
  const [job, setJob] = useState<ResearchJob | null>(null);
  const [err, setErr] = useState("");
  const [showLog, setShowLog] = useState(false);
  const [form, setForm] = useState({ url: "", title: "", text: "" });
  const [adding, setAdding] = useState(false);
  const [uploadNote, setUploadNote] = useState("");
  const wasActive = useRef(false);

  const poll = useCallback(() => {
    api.get<ResearchJob | null>(`/api/persons/${personRef}/research/latest`).then((j) => {
      setJob(j);
      const active = !!j && (j.status === "queued" || j.status === "running");
      if (wasActive.current && !active) onFinished();
      wasActive.current = active;
    }).catch(() => {});
  }, [personRef, onFinished]);

  useEffect(() => { api.get<Health>("/api/health").then(setHealth); poll(); }, [poll]);
  useEffect(() => {
    if (!job || (job.status !== "queued" && job.status !== "running")) return;
    const t = setInterval(poll, 1500);
    return () => clearInterval(t);
  }, [job, poll]);

  const active = job && (job.status === "queued" || job.status === "running");

  async function run() {
    setErr("");
    try { setJob(await api.post<ResearchJob>(`/api/persons/${personRef}/research`)); wasActive.current = true; }
    catch (e) { setErr((e as Error).message); }
  }
  async function addSource(e: FormEvent) {
    e.preventDefault(); setErr(""); setAdding(true);
    try {
      const r = await api.post<{ job: ResearchJob }>(`/api/persons/${personRef}/sources`, form);
      setJob(r.job); wasActive.current = true; setForm({ url: "", title: "", text: "" });
    } catch (e) { setErr((e as Error).message); } finally { setAdding(false); }
  }

  async function upload(file: File | undefined) {
    if (!file) return;
    setErr(""); setUploadNote(""); setAdding(true);
    try {
      if (file.size > 10_000_000) throw new Error("The file is larger than 10 MB.");
      const r = await api.post<{ job: ResearchJob; title: string; characters: number }>(
        `/api/persons/${personRef}/uploads`, { filename: file.name, content_base64: await fileToBase64(file) });
      setJob(r.job); wasActive.current = true;
      setUploadNote(`Added “${r.title}” (${r.characters.toLocaleString()} characters). Processing now.`);
    } catch (e) { setErr((e as Error).message); } finally { setAdding(false); }
  }

  return (
    <section className="card research">
      <div className="row-between"><h3>Research</h3>
        <button className="btn sm primary" onClick={run} disabled={!!active}>{active ? "Running…" : "Run research"}</button></div>
      {health && (
        <div className="providers small">
          <Prov label="Web search" on={health.search.available} name={health.search.provider} />
          <Prov label="LLM extraction" on={health.llm.available} name={health.llm.provider} />
          <Prov label="Embeddings" on name={health.embeddings.provider} />
        </div>
      )}
      {health && !health.llm.available && (
        <p className="small muted">Without an LLM, pages are fetched and indexed so chat can quote them, but no new facts are extracted.</p>
      )}
      {job && (
        <div className="job">
          <div className="stages">{STAGES.map((s) => {
            const idx = STAGES.indexOf(job.stage);
            const cls = job.status === "done" || STAGES.indexOf(s) < idx ? "done" : s === job.stage ? "on" : "";
            return <span key={s} className={cls}>{s}</span>;
          })}</div>
          <div className="bar"><span style={{ width: `${Math.round(job.progress * 100)}%` }} /></div>
          <p className="small">
            <b className={`jobst jobst-${job.status}`}>{job.status}</b>{" "}
            {Object.entries(job.counts).filter(([, v]) => v).map(([k, v]) => `${v} ${COUNT_LABELS[k] ?? k.replace(/_/g, " ")}`).join(" · ")}
          </p>
          {job.cost && <CostLine cost={job.cost} total={job.profile_cost} />}
          {job.error && <ErrorBox message={job.error} />}
          {job.log.length > 0 && <button className="cite-toggle" onClick={() => setShowLog(!showLog)}>{showLog ? "Hide" : "Show"} log ({job.log.length})</button>}
          {showLog && <ol className="joblog small">{job.log.map((l, i) => <li key={i}>{l}</li>)}</ol>}
        </div>
      )}
      <details className="addsrc">
        <summary>Add a source</summary>
        <form onSubmit={addSource}>
          <input type="url" required placeholder="https://… (article, interview, talk page)" value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} />
          <input placeholder="Title (optional)" value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} />
          <textarea rows={4} placeholder="Optional: paste the text (transcript, or a page the server cannot fetch)" value={form.text} onChange={(e) => setForm({ ...form, text: e.target.value })} />
          <button className="btn sm" disabled={adding || !!active}>{adding ? "Adding…" : "Add & process"}</button>
          <p className="small muted">LinkedIn pages are never fetched. Only add public information.</p>
        </form>
        <div className="upload">
          <label className="small"><b>Optional:</b> upload your own document — a profile PDF (LinkedIn “Save to PDF”),
            a LinkedIn data-export CSV (Positions, Education…), or a .txt file.
            <input type="file" accept=".pdf,.csv,.txt,.md" disabled={adding || !!active}
              onChange={(e) => { upload(e.target.files?.[0]); e.target.value = ""; }} />
          </label>
          <p className="small muted">Labelled as supplied by the profile owner. Email addresses and phone numbers are removed;
            from CSV files only career columns are kept.</p>
          {uploadNote && <p className="small">{uploadNote}</p>}
        </div>
      </details>
      {err && <ErrorBox message={err} />}
    </section>
  );
}

function CostLine({ cost, total }: { cost: JobCost; total?: ProfileCost }) {
  const t = cost.llm.tokens;
  const llm = cost.llm.priced ? usd(cost.llm.usd) : "not priced (local/free model)";
  const parts = [
    `LLM ${llm} (${cost.llm.model || "model"}: ${cost.llm_calls} calls, ${cost.llm_cache_hits} cached replies, ` +
      `${(t.input / 1000).toFixed(0)}k in / ${(t.output / 1000).toFixed(0)}k out / ${(t.cache_read / 1000).toFixed(0)}k cache-read tokens)`,
    `${cost.search_credits} search credits`,
  ];
  if (cost.bigquery_gb) parts.push(`patents ${cost.bigquery_gb} GB scanned (free tier; ${usd(cost.bigquery_usd_if_billed)} if billed)`);
  if (cost.youtube_units) parts.push(`${cost.youtube_units} YouTube units (free)`);
  return (
    <p className="small costline" title="Estimate from list prices; search, BigQuery and YouTube use free-tier units">
      <b>Estimated cost of this run: {usd(cost.usd)}</b> · {parts.join(" · ")}
      {total && total.runs > 1 && <><br />All {total.runs} runs for this profile: <b>{usd(total.usd)}</b> · {total.search_credits} search credits · {total.bigquery_gb} GB BigQuery</>}
    </p>
  );
}

function Prov({ label, on, name }: { label: string; on: boolean; name: string }) {
  return <span className={`prov ${on ? "on" : ""}`}><i />{label}<em>{on ? name : "off"}</em></span>;
}
