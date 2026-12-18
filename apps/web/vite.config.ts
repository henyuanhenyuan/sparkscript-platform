import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

// 会话 cookie 按主机隔离：127.0.0.1 和 localhost 各存一份，
// 混用会表现为“已登录却每个页面都要求登录”。开发时统一到 localhost。
function unifyDevHost(): Plugin {
  return {
    name: "unify-dev-host",
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const incoming = req as unknown as {
          headers?: Record<string, string | string[] | undefined>;
          url?: string;
        };
        const host = String(incoming.headers?.host ?? "").split(":")[0];
        if (host !== "127.0.0.1") return next();
        const port = server.config.server.port ?? 5173;
        res.statusCode = 302;
        res.setHeader("Location", `http://localhost:${port}${incoming.url ?? "/"}`);
        res.end();
      });
    },
  };
}

export default defineConfig({
  plugins: [react(), unifyDevHost()],
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes("node_modules/react") || id.includes("node_modules/react-dom")) return "react";
          if (id.includes("node_modules/lucide-react")) return "icons";
          if (id.includes("node_modules/@microsoft/fetch-event-source")) return "sse";
        },
      },
    },
  },
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": { target: "http://127.0.0.1:8000", changeOrigin: true },
      "/mcp": { target: "http://127.0.0.1:8000", changeOrigin: true },
      "/healthz": { target: "http://127.0.0.1:8000", changeOrigin: true },
      "/readyz": { target: "http://127.0.0.1:8000", changeOrigin: true },
    },
  },
});
