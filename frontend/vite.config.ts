import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    host: true, // reachable from a phone on the same network
    proxy: { "/api": process.env.VITE_API_TARGET || "http://127.0.0.1:8000" },
  },
});
