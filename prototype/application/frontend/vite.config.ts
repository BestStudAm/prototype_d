import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes("node_modules/@lezer/")) return "parser";
          if (id.includes("node_modules/@codemirror/")) return "editor";
        },
      },
    },
  },
  server: {
    proxy: {
      "^/api/health$": {
        target: "http://127.0.0.1:8000",
        rewrite: () => "/health",
      },
      "/api/v1": { target: "http://127.0.0.1:8000" },
    },
  },
});
import tailwindcss from "@tailwindcss/vite";
