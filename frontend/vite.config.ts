import { resolve } from "node:path";
import { defineConfig } from "vite";

// Multi-page app: the chat page (index.html) and the dashboard (dashboard.html).
export default defineConfig({
  build: {
    rollupOptions: {
      input: {
        main: resolve(process.cwd(), "index.html"),
        dashboard: resolve(process.cwd(), "dashboard.html"),
      },
    },
  },
});
