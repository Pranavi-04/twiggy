import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The built app is served by FastAPI from the same origin, so the browser only ever talks to
// one host. In `npm run dev`, Vite proxies the API to the backend instead.
const api = process.env.TWIGGY_API ?? "http://localhost:8010";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    proxy: { "/api": { target: api, changeOrigin: true } },
  },
  build: { outDir: "dist", emptyOutDir: true },
});
