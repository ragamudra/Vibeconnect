import { lazy, Suspense, useEffect, useState } from "react";
import { Link, Route, Routes, useLocation } from "react-router-dom";
import { adminKey, api, countVisit } from "./lib/api";
import AdminHome, { AdminGate, AdminPerson, AdminUsage } from "./pages/Admin";
import Sources from "./pages/Sources";
import Home from "./pages/Home";
import Confirm from "./pages/Confirm";
import PersonLayout from "./pages/PersonLayout";
import Overview from "./pages/Overview";
import Chat from "./pages/Chat";
import EvidenceExplorer from "./pages/EvidenceExplorer";
import { Loader } from "./components/Loader";

const GraphView = lazy(() => import("./pages/GraphView"));

export default function App() {
  // Show the Admin link only in a tab where an admin has signed in.
  const [admin, setAdmin] = useState(!!adminKey());
  useEffect(() => {
    const on = () => setAdmin(!!adminKey());
    window.addEventListener("vc-admin", on);
    return () => window.removeEventListener("vc-admin", on);
  }, []);
  // Optional link back to the owner's website (SITE_LINK_URL / SITE_LINK_LABEL).
  const [siteLink, setSiteLink] = useState<{ url: string; label: string } | null>(null);
  useEffect(() => { api.get<{ site_link: { url: string; label: string } | null }>("/api/meta").then((m) => setSiteLink(m.site_link)).catch(() => {}); }, []);
  // One page view per page (admin pages and admins are not counted).
  const { pathname } = useLocation();
  useEffect(() => { if (!pathname.startsWith("/admin")) countVisit(); }, [pathname]);
  return (
    <div className="app">
      <header className="topbar">
        {siteLink && (
          <a href={siteLink.url} className="topbar-back" title={`Back to ${siteLink.label}`} aria-label={`Back to ${siteLink.label}`}>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M3 10.5 12 3l9 7.5" /><path d="M5 9.5V20h5v-6h4v6h5V9.5" />
            </svg>
            <span>{siteLink.label}</span>
          </a>)}
        <Link to="/" className="brand">
          <img src="/favicon.svg" alt="" width={28} height={28} />
          <span>Vibe <b>Connect</b></span>
        </Link>
        <div className="topbar-right">
          {admin && <Link to="/admin" className="btn ghost sm">Admin</Link>}
        </div>
      </header>
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/new" element={<AdminGate><Home create /></AdminGate>} />
        <Route path="/admin" element={<AdminGate><AdminHome /></AdminGate>} />
        <Route path="/admin/usage" element={<AdminGate><AdminUsage /></AdminGate>} />
        <Route path="/admin/p/:ref" element={<AdminGate><AdminPerson /></AdminGate>} />
        <Route path="/identify/:searchId" element={<Confirm />} />
        <Route path="/p/:ref" element={<PersonLayout />}>
          <Route index element={<Overview />} />
          <Route path="graph" element={<Suspense fallback={<Loader label="Loading graph" />}><GraphView /></Suspense>} />
          <Route path="chat" element={<Chat />} />
          <Route path="sources" element={<Sources />} />
          <Route path="evidence" element={<EvidenceExplorer />} />
        </Route>
        <Route path="*" element={<main className="page"><p>Page not found. <Link to="/">Go home</Link></p></main>} />
      </Routes>
    </div>
  );
}
