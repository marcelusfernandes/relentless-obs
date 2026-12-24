import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The app is served by the `ui` service next to its API, at a hostname or under a path prefix.
// `base: "./"` and relative API URLs keep the build independent of that choice.
const mock = "http://127.0.0.1:8787";

export default defineConfig({
  base: "./",
  plugins: [react()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  server: { host: "127.0.0.1", port: 5180, strictPort: true, proxy: { "/api": mock, "/auth": mock } },
});
