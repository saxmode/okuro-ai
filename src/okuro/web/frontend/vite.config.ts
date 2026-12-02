import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import path from "path";
import { okuroAliases } from "./vite.aliases";
import { readFile, writeFile } from "node:fs/promises";

// Stamp `__BUILD_ID__` in dist/sw.js with a build-time timestamp so the browser
// detects a new service worker on every deploy, installs it, and triggers the
// `controllerchange` handler in index.html → open tabs auto-reload onto the
// new bundle. See sw.js for the other half.
//
// The stamp follows the RESOLVED outDir, not a hard-coded ../dist: the
// auto-deploy builds into a staging dir (OKURO_DIST_OUT) and swaps it live only
// when the matching backend starts, and a stamp aimed at ../dist would rewrite
// the LIVE sw.js mid-build — the exact version flip the staging exists to stop.
function swBuildStamp(): Plugin {
  let outDir = "";
  return {
    name: "okuro-sw-build-stamp",
    apply: "build",
    configResolved(config) {
      outDir = path.resolve(config.root, config.build.outDir);
    },
    async closeBundle() {
      const stamp = String(Date.now());
      const swPath = path.join(outDir, "sw.js");
      try {
        const src = await readFile(swPath, "utf8");
        const stamped = src.replace('"__BUILD_ID__"', `"${stamp}"`);
        await writeFile(swPath, stamped);
      } catch (err) {
        this.warn(`sw build-stamp skipped: ${(err as Error).message}`);
      }
      // The same stamp as build.json: the server puts it in index.html as
      // <meta name="okuro-build"> and sw-register.js polls /build.json, so a
      // page reloads onto a new build even when its service worker never
      // fires controllerchange (todo 9eede385: the app window kept the old
      // bundle after a deploy).
      try {
        await writeFile(path.join(outDir, "build.json"), JSON.stringify({ build: stamp }) + "\n");
      } catch (err) {
        this.warn(`build.json skipped: ${(err as Error).message}`);
      }
    },
  };
}

export default defineConfig({
  plugins: [react(), swBuildStamp()],
  // THIS TREE'S dep-optimizer cache (todo 9e009498). Worktrees symlink main's
  // node_modules, so the default `node_modules/.vite` was ONE cache for every
  // tree's dev server: one tree re-optimising deps broke another's running
  // server. Ignored by .gitignore's `.vite`.
  cacheDir: path.resolve(__dirname, ".vite"),
  resolve: {
    // Shared with the two export configs — see vite.aliases.ts for why.
    alias: okuroAliases(__dirname),
  },
  build: {
    // OKURO_DIST_OUT: the deploy hook's staging dir (see scripts/swap-dist.py).
    // Unset, the build goes where it always went.
    outDir: process.env.OKURO_DIST_OUT || "../dist",
    emptyOutDir: true,
    rollupOptions: {
      output: {
        manualChunks: {
          vendor: ["react", "react-dom", "react-router"],
          query: ["@tanstack/react-query"],
          ui: ["clsx", "tailwind-merge", "class-variance-authority", "lucide-react"],
          // Heavy, route-local libs — pinned to their own chunks so they
          // never leak into the entry bundle. markdown is lazy-loaded by
          // markdown-content; flow libs are only used by the /flow route.
          markdown: ["react-markdown", "remark-gfm"],
          flow: ["@xyflow/react", "@dagrejs/dagre"],
        },
      },
    },
  },
  server: {
    // 3000-3099 is the host's convention for web UIs, and 3071 specifically is
    // where the redesigned shell has been reviewed since p1 — it was the sibling
    // app's port, and p2 made the sibling app into this one's frame, so the port
    // came with it. `strictPort` because a silent fallback to 5173 means the
    // reviewer opens the port they were told and sees whatever was there before.
    port: 3071,
    strictPort: true,
    fs: {
      // Allow importing the prism board kit assets (?raw) from the sibling
      // package dir for the deck v2 shadow-DOM runtime.
      // and okuro's manual of its own app (shell/chat/manual.ts), which lives in
      // the Python package so the server ships it too.
      allow: [
        path.resolve(__dirname, "."),
        path.resolve(__dirname, "../../prism/kit"),
        path.resolve(__dirname, "../ui_manual.json"),
      ],
    },
    proxy: {
      "/api": {
        target: "http://localhost:13333",
        changeOrigin: true,
      },
      "/health": {
        target: "http://localhost:13333",
        changeOrigin: true,
      },
      // THE ENGINE SHEET, and without it the dev server is not okuro. index.html
      // links `/engine.css` (line 52) and it is deliberately NOT under /api,
      // because a stylesheet fetch cannot attach a bearer — so it needs its own
      // proxy entry rather than riding the one above. In production it is
      // same-origin and served by the daemon. Every colour, type size, radius
      // and motion value in both the shell and the pages resolves through it;
      // unproxied, dev renders the fallback literals and every measurement
      // taken against it is a measurement of the fallbacks.
      "/engine.css": {
        target: "http://localhost:13333",
        changeOrigin: true,
      },
      "/ws": {
        target: "ws://localhost:13333",
        ws: true,
      },
      // THE GUIDED TOUR'S FILES (script + audio) — outside /api for the same
      // reason as /engine.css: an <audio src> cannot attach a bearer. Served
      // by the backend from src/okuro/web/onboarding/ (okuro/web/tour_page.py).
      "/tour/": {
        target: "http://localhost:13333",
        changeOrigin: true,
      },
    },
  },
});
