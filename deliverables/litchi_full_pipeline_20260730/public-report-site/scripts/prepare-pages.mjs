import { cp, mkdir, rm } from "node:fs/promises";

const output = new URL("../pages-dist/", import.meta.url);
const client = new URL("../dist/client/", import.meta.url);
const server = new URL("../dist/server/", import.meta.url);

await rm(output, { recursive: true, force: true });
await mkdir(output, { recursive: true });
await cp(client, output, { recursive: true });
await cp(new URL("index.js", server), new URL("_worker.js", output));
await cp(new URL("index.js", server), new URL("index.js", output));
await cp(new URL("__vite_rsc_assets_manifest.js", server), new URL("__vite_rsc_assets_manifest.js", output));
await cp(new URL("ssr/", server), new URL("ssr/", output), { recursive: true });
await cp(new URL("image-config.json", server), new URL("image-config.json", output));
await cp(new URL("vinext-server.json", server), new URL("vinext-server.json", output));
await cp(new URL("vinext-externals.json", server), new URL("vinext-externals.json", output));
await rm(new URL("wrangler.json", server), { force: true });
await rm(new URL("../.wrangler/deploy/config.json", import.meta.url), { force: true });

console.log("Prepared Cloudflare Pages advanced-mode output in pages-dist/");
