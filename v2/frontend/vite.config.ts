import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const devBackend = process.env.VITE_DEV_BACKEND || "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [
    react(),
    tailwindcss(),
    {
      name: "sentinel-release",
      transformIndexHtml() {
        const sha = process.env.VERCEL_GIT_COMMIT_SHA || process.env.SENTINEL_RELEASE_SHA || "";
        return [{
          tag: "meta",
          attrs: { name: "sentinel-release", content: /^[a-f0-9]{40}$/.test(sha) ? sha : "unknown" },
          injectTo: "head" as const,
        }];
      },
    },
  ],
  build: {
    modulePreload: {
      resolveDependencies(_filename, deps) {
        return deps.filter(
          (dep) =>
            !dep.includes("vendor-spline") &&
            !dep.includes("vendor-flow") &&
            !dep.includes("vendor-motion") &&
            !dep.includes("AgentWorkspace") &&
            !dep.includes("EvaluationLab")
        );
      },
    },
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes("@splinetool")) return "vendor-spline";
          if (id.includes("reactflow") || id.includes("d3-")) return "vendor-flow";
          if (id.includes("framer-motion")) return "vendor-motion";
          if (id.includes("react-dom") || id.includes("react/")) return "vendor-react";
        },
      },
    },
  },
  server: {
    proxy: {
      "/api": { target: devBackend, changeOrigin: true },
      "/health": { target: devBackend, changeOrigin: true },
      "/ws": {
        target: devBackend.replace(/^http/, "ws"),
        ws: true,
        changeOrigin: true,
      },
    },
  },
});
