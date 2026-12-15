// 启动 5182 合成体验。API 与构建产物独立于真实识别和旧系统。
import { once } from "node:events";
import { resolve } from "node:path";
import { build, preview, frontendRoot } from "../frontend/tooling/vite.mjs";
import { createMockBackend } from "../frontend/tests/fixtures/mock-bond.mjs";

const backend = createMockBackend({ quickLogin: true });
backend.listen(0, "127.0.0.1");
await once(backend, "listening");
process.env.BOND_API_TARGET = "http://127.0.0.1:" + backend.address().port;
process.env.VITE_BOND_DEMO = "1";
delete process.env.VITE_BOND_LOCAL_RECOGNITION;
try {
  const config = {
    root: frontendRoot,
    configLoader: "runner",
    build: { outDir: resolve(frontendRoot, "../.local/bond-demo-dist"), emptyOutDir: true },
    preview: { port: 5182 }
  };
  await build(config);
  const vite = await preview(config);
  vite.printUrls();
} catch (error) {
  backend.close();
  throw error;
}
