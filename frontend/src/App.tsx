import { lazy, Suspense, useEffect, useState } from "react";
import { Link, Route, Routes } from "react-router-dom";
import { adminKey } from "./lib/api";
import AdminHome, { AdminGate, AdminPerson } from "./pages/Admin";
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
  return (
    <div className="app">
      <header className="topbar">
        <Link to="/" className="brand">
          <img src="/favicon.svg" alt="" width={28} height={28} />
          <span>Vibe <b>Connect</b></span>
        </Link>
        <a href="https://mathangisri.com/apps/vibeconnect/" className="topbar-home">← mathangisri.com</a>
        {admin && <Link to="/admin" className="btn ghost sm topbar-admin">Admin</Link>}
      </header>
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/new" element={<AdminGate><Home create /></AdminGate>} />
        <Route path="/admin" element={<AdminGate><AdminHome /></AdminGate>} />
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
