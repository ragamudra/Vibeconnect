import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

// Social-share metadata lives in index.html so crawlers see it without JavaScript. Absolute URLs come
// from PUBLIC_SITE_URL (set by backend/scripts/publish.py from .env); without it they stay relative.
const siteUrl = (process.env.PUBLIC_SITE_URL || "").trim().replace(/\/+$/, "");
const siteMeta = (): Plugin => ({
  name: "site-meta",
  transformIndexHtml: (html) => html.replaceAll("%SITE_URL%", siteUrl),
});

export default defineConfig({
  plugins: [react(), siteMeta()],
  server: {
    host: true, // reachable from a phone on the same network
    proxy: { "/api": process.env.VITE_API_TARGET || "http://127.0.0.1:8000" },
  },
});
