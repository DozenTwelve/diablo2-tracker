// The app's modules in Node, loaded through vite, for the check scripts and organize.mjs:
//   await withApp(async ({ load, parser }) => { const { x } = await load("/src/lib/x.js"); const wasm = await parser(); ... });
// The server is closed after, also when the body throws.
import { readFileSync } from "node:fs";
import { createServer } from "vite";

// Node can't fetch the .wasm by URL, so init the shared module instance with the bytes first
export const initParser = (wasm) => wasm.initSync({ module: readFileSync(new URL("../wasm/pkg/d2_parser_bg.wasm", import.meta.url)) });

// Writing out's files over files one by one, a write cut off after any of them leaves every item on some save (twice is
// fine), as many copies as there are at the end. parse(name, bytes) -> json; dropped: items meant to go
export function assertNoPrefixLoses(files, out, { parse, dropped = [] }) {
  const fingerprint = (item) => JSON.stringify({ ...item, position: undefined });
  const all = (j) => (Array.isArray(j) ? j.flatMap((tab) => tab.items) : [...j.items, ...(j.merc_items?.items ?? [])]);
  const parsed = new Map(); // bytes -> fingerprints
  const count = (saves) => {
    const counts = new Map();
    for (const { name, bytes } of saves) {
      if (!parsed.has(bytes)) parsed.set(bytes, all(parse(name, bytes)).map(fingerprint));
      for (const f of parsed.get(bytes)) counts.set(f, (counts.get(f) ?? 0) + 1);
    }
    return counts;
  };
  const folder = new Map(files.filter((f) => /\.d2[si]$/.test(f.name)).map((f) => [f.name, f]));
  const want = count(folder.values());
  for (const f of dropped.map(fingerprint)) want.set(f, want.get(f) - 1);
  out.forEach((f, i) => {
    folder.set(f.name, f);
    const now = count(folder.values());
    for (const [fp, n] of want)
      if ((now.get(fp) ?? 0) < n) throw new Error(`a write cut off after file ${i + 1} of ${out.length} (${f.name}) leaves an item on no save`);
  });
}

export async function withApp(body) {
  // No dep scan: modules load for SSR, and a scan still running when the server closes prints a stack
  const vite = await createServer({ server: { middlewareMode: true, hmr: false }, appType: "custom", logLevel: "error", optimizeDeps: { noDiscovery: true } });
  try {
    const load = (path) => vite.ssrLoadModule(path);
    const parser = async () => {
      const wasm = await load("/wasm/pkg/d2_parser.js");
      initParser(wasm);
      return wasm;
    };
    await body({ load, parser });
  } finally {
    await vite.close();
  }
}
