import { useCallback, useEffect, useState } from "react";
import { NavLink, Outlet, useOutletContext, useParams } from "react-router-dom";
import { api } from "../lib/api";
import type { PersonSummary } from "../lib/types";
import { ErrorBox, Loader } from "../components/Loader";

export interface PersonCtx { person: PersonSummary; refresh: () => void }
export const usePerson = () => useOutletContext<PersonCtx>();

const TABS = [
  { to: "", label: "Overview", icon: "◎" },
  { to: "graph", label: "Graph", icon: "⬡" },
  { to: "chat", label: "Ask", icon: "✦" },
  { to: "evidence", label: "Evidence", icon: "❒" },
];

export default function PersonLayout() {
  const { ref = "" } = useParams();
  const [person, setPerson] = useState<PersonSummary | null>(null);
  const [err, setErr] = useState("");
  const refresh = useCallback(() => {
    api.get<PersonSummary>(`/api/persons/${ref}`).then(setPerson).catch((e) => setErr(e.message));
  }, [ref]);
  useEffect(refresh, [refresh]);

  if (err) return <main className="page"><ErrorBox message={err} /></main>;
  if (!person) return <main className="page"><Loader /></main>;

  return (
    <div className="person-shell">
      <div className="person-head">
        <div className="avatar sm">{person.display_name.split(" ").map((w) => w[0]).slice(0, 2).join("")}</div>
        <div className="grow"><h2>{person.display_name}</h2><p className="muted small">{person.headline}</p></div>
        <span className={`badge vis-${person.visibility}`}>{person.visibility === "public_demo" ? "Public demo" : "Private"}</span>
      </div>
      <nav className="tabs" aria-label="Profile sections">
        {TABS.map((t) => (
          <NavLink key={t.to} to={t.to} end={t.to === ""} className={({ isActive }) => (isActive ? "active" : "")}>
            <span className="ti" aria-hidden>{t.icon}</span><span>{t.label}</span>
          </NavLink>
        ))}
      </nav>
      <Outlet context={{ person, refresh } satisfies PersonCtx} />
    </div>
  );
}
