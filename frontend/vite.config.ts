import react from "@vitejs/plugin-react";
import path from "node:path";
import { VitePWA } from "vite-plugin-pwa";
// defineConfig from vitest/config carries the `test` types, so no triple-slash
// reference directive is needed (and the lint rule forbids one alongside this import).
import { configDefaults, defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [
    react(),
    VitePWA({
      // "prompt": a new version waits until the person taps Update, so a deploy
      // never reloads the page under a half-filled payment form.
      registerType: "prompt",
      manifest: {
        id: "/",
        name: "Wilkem Ventures",
        short_name: "Wilkem",
        description: "Wilkem Ventures property management",
        lang: "en",
        start_url: "/",
        scope: "/",
        display: "standalone",
        background_color: "#F8FAFC",
        theme_color: "#F8FAFC",
        icons: [
          { src: "/icons/icon-192.png", sizes: "192x192", type: "image/png" },
          { src: "/icons/icon-512.png", sizes: "512x512", type: "image/png" },
          { src: "/icons/icon-maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
        ],
      },
      workbox: {
        // Only the app's own files are cached. Do NOT add runtimeCaching for the
        // API: it would leave tenant and financial records on people's phones.
        globPatterns: ["**/*.{js,css,html}", "**/inter-latin-wght-normal-*.woff2", "icons/icon.svg"],
        navigateFallbackDenylist: [/^\/api\//],
      },
    }),
  ],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  server: {
    port: 5173,
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks: {
          "form-vendor": ["react-hook-form", "@hookform/resolvers", "zod"],
          "query-vendor": ["@tanstack/react-query"],
        },
      },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    css: false,
    // Playwright owns e2e/*.spec.ts (run via `npm run test:e2e`). Without this,
    // vitest globs those specs and fails to collect them (Playwright's test
    // runtime isn't vitest's), breaking the `npm test` CI gate.
    exclude: [...configDefaults.exclude, "e2e/**"],
  },
});
