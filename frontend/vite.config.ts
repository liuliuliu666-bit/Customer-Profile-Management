import { fileURLToPath, URL } from "node:url";
import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

const recognitionMode = process.env.VITE_BOND_LOCAL_RECOGNITION;
const recognitionTarget = recognitionMode === "acceptance" ? "http://127.0.0.1:8872" : "http://127.0.0.1:8871";
if (recognitionMode && process.env.BOND_API_TARGET !== recognitionTarget) {
  throw new Error("本地真实识别模式必须绑定专用隔离后端 " + recognitionTarget);
}

const target = new URL(process.env.BOND_API_TARGET || "http://127.0.0.1:8010");
if (
  !["http:", "https:"].includes(target.protocol) ||
  !["127.0.0.1", "localhost", "[::1]"].includes(target.hostname) ||
  target.username || target.password || target.pathname !== "/" || target.search || target.hash
) {
  throw new Error("BOND_API_TARGET must be a loopback HTTP origin.");
}

const proxy = { "/api": { target: target.origin, changeOrigin: true } };

export default defineConfig({
  plugins: [vue()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  server: { host: "127.0.0.1", port: 5180, strictPort: true, proxy },
  preview: { host: "127.0.0.1", port: 5181, strictPort: true, proxy },
  build: { outDir: "dist", sourcemap: false }
});
