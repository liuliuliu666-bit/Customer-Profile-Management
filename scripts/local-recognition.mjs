// 启动新版识别进程并将 Pure Admin 绑定到该进程；握手失败或子进程退出即关闭入口。
import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { parseEnv } from "node:util";
import { setTimeout as delay } from "node:timers/promises";
import { build, frontendRoot } from "../frontend/tooling/vite.mjs";
import { createStaticProxyServer } from "./serve-production.mjs";

const workspace = resolve(frontendRoot, "..");
const acceptance = process.argv.includes("--acceptance");
// 真实识别读取本机配置，终端变量优先。密钥只注入后端子进程。
const privateConfigs = [resolve(workspace, ".local/qwen.env"), resolve(workspace, ".local/glm.env")];
const smartyConfig = resolve(workspace, ".local/smarty.env");
let localEnv = {};
let smartyLocal = {};
if (!acceptance) {
  for (const privateConfig of privateConfigs) {
    try {
      localEnv = { ...localEnv, ...parseEnv(readFileSync(privateConfig, "utf8")) };
    } catch (error) {
      if (error.code !== "ENOENT") {
        console.error("无法读取视觉模型配置文件，请检查 .local/qwen.env 或 .local/glm.env 的权限。");
        process.exit(1);
      }
    }
  }
  try {
    smartyLocal = parseEnv(readFileSync(smartyConfig, "utf8"));
  } catch (error) {
    if (error.code !== "ENOENT") {
      console.error("无法读取 .local/smarty.env，请检查文件权限。");
      process.exit(1);
    }
  }
}
const backendEnv = { ...process.env };
if (backendEnv.BOND_STORAGE_LIMIT_GB === undefined && backendEnv.BOND_STORAGE_LIMIT_BYTES === undefined) {
  backendEnv.BOND_STORAGE_LIMIT_GB = "64";
}
// Google 街景在纯 headless 下会返回空 canvas；本机也使用可见渲染，服务器由 Xvfb 隐藏。
if (backendEnv.BOND_BROWSER_HEADLESS === undefined) backendEnv.BOND_BROWSER_HEADLESS = "0";
backendEnv.BOND_EVIDENCE_WORKER_MODE = "subprocess";
if (!backendEnv.BOND_BROWSER_DEBUG_PORT) backendEnv.BOND_BROWSER_DEBUG_PORT = "9223";
const visionKeys = [
  "BOND_VISION_ENABLED", "BOND_VISION_API_KEY", "BOND_VISION_MODEL", "BOND_VISION_ENDPOINT",
  "BOND_VISION_EXTRA_HOSTS", "BOND_VISION_TIMEOUT", "BOND_VISION_MAX_PAGES",
  "BOND_VISION_MAX_TOKENS", "BOND_VISION_VERIFY_FIELDS",
  "BOND_SORT_QWEN_ENABLED", "BOND_SORT_QWEN_API_KEY", "BOND_SORT_QWEN_MODEL",
  "BOND_SORT_QWEN_ENDPOINT", "BOND_SORT_QWEN_EXTRA_HOSTS", "BOND_SORT_QWEN_TIMEOUT",
  "BOND_SORT_QWEN_MAX_PAGES", "BOND_SORT_QWEN_MAX_TOKENS",
  "BOND_LOCAL_AGENT_ENABLED", "BOND_LOCAL_AGENT_MAX_CALLS", "BOND_LOCAL_AGENT_TIMEOUT",
  "BOND_LOCAL_AGENT_VERIFY_FIELDS", "BOND_OCR_ENGINE",
];
for (const key of visionKeys) {
  if (!acceptance && backendEnv[key] === undefined && localEnv[key] !== undefined) {
    backendEnv[key] = localEnv[key];
  }
}
for (const name of ["AUTH_ID", "AUTH_TOKEN", "ENDPOINT", "TIMEOUT", "MIN_INTERVAL",
  "CONCURRENCY", "DAILY_BUDGET", "MODE"]) {
  const key = name.startsWith("AUTH_") ? "SMARTY_" + name : "BOND_SMARTY_" + name;
  if (!acceptance && backendEnv[key] === undefined && smartyLocal[key] !== undefined) {
    backendEnv[key] = smartyLocal[key];
  }
}
const windows = process.platform === "win32";
const name = windows ? "Scripts/python.exe" : "bin/python";
const python = process.env.BOND_LOCAL_PYTHON || resolve(workspace, ".venv", name);
if (!existsSync(python)) {
  console.error("新版识别需要本仓库 .venv 与 backend/requirements.txt，或通过 BOND_LOCAL_PYTHON 指定解释器绝对路径。");
  process.exit(1);
}
const frontendPort = acceptance ? 5184 : 5183;
const target = acceptance ? "http://127.0.0.1:8872" : "http://127.0.0.1:8871";
try {
  const existing = await fetch(target + "/api/local-recognition/health", { signal: AbortSignal.timeout(800) });
  if (existing.status === 404 || existing.ok) {
    console.error(`${acceptance ? "5184" : "5183"} 已有实例运行，请先使用现有入口。`);
    process.exit(1);
  }
} catch {
  // 端口未监听，继续启动。
}
const launchId = randomUUID();
const backend = spawn(python, ["-B", "-u", "-m", "backend.app.api.local_case_api", ...(acceptance ? ["--acceptance"] : [])], {
  cwd: workspace,
  stdio: "inherit",
  env: { ...backendEnv, PYTHONIOENCODING: "utf-8", BOND_LOCAL_LAUNCH_ID: launchId }
});
let childError;
let frontendServer;
let closing = false;
let evidenceWorker;
let evidenceRestartTimer;
let retryDelay = 800;
function startEvidenceWorker() {
  if (closing || backend.killed) return;
  evidenceWorker = spawn(python, ["-B", "-u", "-m", "backend.app.workers.address_evidence_worker",
    ...(acceptance ? ["--acceptance"] : [])], {
    cwd: workspace,
    stdio: "inherit",
    env: { ...backendEnv, PYTHONIOENCODING: "utf-8" }
  });
  evidenceWorker.once("spawn", () => { retryDelay = 800; });
  evidenceWorker.once("exit", code => {
    if (closing) return;
    console.error(`地址证据 Worker 已退出（${code}），${retryDelay}ms 后重启。`);
    clearTimeout(evidenceRestartTimer);
    evidenceRestartTimer = setTimeout(startEvidenceWorker, retryDelay);
    retryDelay = Math.min(retryDelay * 2, 10_000);
  });
}
startEvidenceWorker();
backend.once("error", error => { childError = error.code || "Python"; });
backend.once("exit", code => {
  childError = "Python exited (" + code + ")";
  if (frontendServer && !closing) {
    console.error("本地识别后端已停止，浏览器入口已关闭。");
    process.exit(1);
  }
});
process.once("exit", () => {
  backend.kill();
  evidenceWorker?.kill();
});
for (const signal of ["SIGINT", "SIGTERM"]) {
  process.once(signal, () => {
    closing = true;
    clearTimeout(evidenceRestartTimer);
    evidenceWorker?.kill();
    backend.kill();
    process.exit(0);
  });
}

async function assertWorker() {
  if (childError) throw new Error(childError);
  const response = await fetch(target + "/api/local-recognition/health", {
    headers: { "X-Bond-Launcher": launchId }, signal: AbortSignal.timeout(1500)
  });
  const runtime = response.ok && await response.json();
  if (!runtime || runtime.service !== "bond-local-recognition") {
    throw new Error("隔离识别后端身份校验失败");
  }
  if (runtime.pillow !== "ok" || runtime.cv2 !== "ok" || runtime.image_decoder !== "ok") {
    throw new Error("图片解码组件不可用（Pillow=" + runtime.pillow + "，cv2=" + runtime.cv2 +
      "），请从非沙箱进程启动");
  }
  return runtime;
}

try {
  const deadline = Date.now() + (process.stdin.isTTY && !acceptance ? 300_000 : 30_000);
  for (;;) {
    try {
      await assertWorker();
      break;
    } catch (error) {
      if (error.message?.startsWith("图片解码组件不可用")) throw error;
      if (childError || Date.now() >= deadline) throw new Error(childError || error.message);
      await delay(300);
    }
  }
  process.env.BOND_API_TARGET = target;
  process.env.VITE_BOND_DEMO = "0";
  process.env.VITE_BOND_LOCAL_RECOGNITION = acceptance ? "acceptance" : "1";
  const config = {
    root: frontendRoot,
    configLoader: "runner",
    build: { outDir: resolve(workspace, acceptance ? ".local/bond-recognition-acceptance-dist" : ".local/bond-recognition-dist"), emptyOutDir: true },
    preview: { port: frontendPort, strictPort: true }
  };
  await build(config);
  const runtime = await assertWorker();
  console.log("Python", runtime.python, runtime.python_version, "| PDF417", runtime.barcode, "| 人物照片", runtime.portrait);
  console.log("识别 Worker", runtime.workers);
  const dist = resolve(workspace, acceptance ? ".local/bond-recognition-acceptance-dist" : ".local/bond-recognition-dist");
  frontendServer = createStaticProxyServer({
    distRoot: dist,
    target,
    host: "127.0.0.1",
  });
  await new Promise((resolveReady, rejectReady) => {
    frontendServer.once("error", rejectReady);
    frontendServer.listen(frontendPort, "127.0.0.1", resolveReady);
  });
  console.log(acceptance ? "本地真实识别 · 合成验收" : "本地真实识别");
  console.log(`BOND production frontend: http://127.0.0.1:${frontendPort}`);
} catch (error) {
  closing = true;
  clearTimeout(evidenceRestartTimer);
  evidenceWorker?.kill();
  backend.kill();
  frontendServer?.close();
  console.error("本地真实识别入口启动失败。请检查 Python、回环端口和首次设置密码。", error.message);
  process.exitCode = 1;
}
