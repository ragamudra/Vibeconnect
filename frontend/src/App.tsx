import { lazy, Suspense } from "react";
import { Link, Route, Routes } from "react-router-dom";
import Home from "./pages/Home";
import Confirm from "./pages/Confirm";
import PersonLayout from "./pages/PersonLayout";
import Overview from "./pages/Overview";
import Chat from "./pages/Chat";
import EvidenceExplorer from "./pages/EvidenceExplorer";
import { Loader } from "./components/Loader";

const GraphView = lazy(() => import("./pages/GraphView"));

export default function App() {
  return (
    <div className="app">
      <header className="topbar">
        <Link to="/" className="brand">
          <img src="/favicon.svg" alt="" width={28} height={28} />
          <span>Vibe <b>Connect</b></span>
        </Link>
      </header>
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/identify/:searchId" element={<Confirm />} />
        <Route path="/p/:ref" element={<PersonLayout />}>
          <Route index element={<Overview />} />
          <Route path="graph" element={<Suspense fallback={<Loader label="Loading graph" />}><GraphView /></Suspense>} />
          <Route path="chat" element={<Chat />} />
          <Route path="evidence" element={<EvidenceExplorer />} />
        </Route>
        <Route path="*" element={<main className="page"><p>Page not found. <Link to="/">Go home</Link></p></main>} />
      </Routes>
    </div>
  );
}
