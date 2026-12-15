import assert from "node:assert/strict";
import { createServer } from "node:http";
import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { createStaticProxyServer } from "../../scripts/serve-production.mjs";

test("production static server serves immutable assets, SPA routes and same-origin API", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "bond-static-"));
  const api = createServer((request, response) => {
    if (request.url === "/api/auth/me") {
      response.writeHead(401, { "Content-Type": "application/json" });
      response.end('{"detail":"login"}');
      return;
    }
    response.writeHead(404);
    response.end();
  });
  await new Promise(resolve => api.listen(0, "127.0.0.1", resolve));
  const frontend = createStaticProxyServer({
    distRoot: root,
    target: `http://127.0.0.1:${api.address().port}`,
  });
  try {
    await mkdir(path.join(root, "assets"));
    await writeFile(path.join(root, "index.html"), "<!doctype html><div id=\"app\"></div>");
    await writeFile(path.join(root, "assets", "app.js"), "console.log('bond')");
    await new Promise(resolve => frontend.listen(0, "127.0.0.1", resolve));
    const origin = `http://127.0.0.1:${frontend.address().port}`;
    const asset = await fetch(origin + "/assets/app.js");
    assert.equal(asset.status, 200);
    assert.match(asset.headers.get("cache-control"), /immutable/);
    assert.match(await asset.text(), /bond/);
    const route = await fetch(origin + "/cases/2026120102");
    assert.equal(route.status, 200);
    assert.match(await route.text(), /id="app"/);
    const apiResponse = await fetch(origin + "/api/auth/me");
    assert.equal(apiResponse.status, 401);
    assert.deepEqual(await apiResponse.json(), { detail: "login" });
    const traversal = await fetch(origin + "/%2e%2e/package.json");
    assert.equal(traversal.status, 404);
  } finally {
    if (frontend.listening) {
      frontend.closeAllConnections();
      await new Promise(resolve => frontend.close(resolve));
    }
    api.closeAllConnections();
    await new Promise(resolve => api.close(resolve));
    await rm(root, { recursive: true, force: true });
  }
});
