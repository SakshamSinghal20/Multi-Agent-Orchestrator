import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The dev server proxies the API so the browser sees one origin, as it does when FastAPI serves the build.
// changeOrigin stays false: the API's same-origin check compares the browser's Origin with the Host it receives.
export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": { target: "http://127.0.0.1:8000", changeOrigin: false } } },
});
