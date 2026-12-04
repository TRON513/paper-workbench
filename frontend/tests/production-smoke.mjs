import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { setTimeout } from "node:timers/promises";

const hostname = "127.0.0.1";
const port = "3917";
const origin = `http://${hostname}:${port}`;
const server = spawn(process.execPath, [".next/standalone/server.js"], {
  env: { ...process.env, HOSTNAME: hostname, PORT: port },
  stdio: "inherit",
});

async function openWorkspace() {
  for (let attempt = 0; attempt < 30; attempt += 1) {
    assert.equal(server.exitCode, null, "The standalone server exited before serving the workspace");
    try {
      return await fetch(`${origin}/workspace/`, { signal: AbortSignal.timeout(1000) });
    } catch {
      await setTimeout(200);
    }
  }
  throw new Error("The standalone server did not serve the workspace in time");
}

try {
  const page = await openWorkspace();
  assert.equal(page.status, 200, "The workspace HTML must be available");
  const html = await page.text();
  const matches = html.matchAll(/\b(?:src|href)="(\/_next\/static\/[^"?]+\.(?:css|js))(?:\?[^"]*)?"/g);
  const assets = [...new Set(Array.from(matches, (match) => match[1]))];
  assert(assets.some((path) => path.endsWith(".css")), "The workspace must reference a stylesheet");
  assert(assets.some((path) => path.endsWith(".js")), "The workspace must reference a JavaScript bundle");

  for (const path of assets) {
    const asset = await fetch(origin + path, { signal: AbortSignal.timeout(1000) });
    assert.equal(asset.status, 200, `Missing standalone asset: ${path}`);
    assert.match(asset.headers.get("content-type") ?? "", path.endsWith(".css") ? /text\/css/ : /javascript/);
    await asset.body?.cancel();
  }
  console.log(`Production smoke passed: workspace HTML and ${assets.length} CSS/JavaScript assets`);
} finally {
  server.kill();
}
