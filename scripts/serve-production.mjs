// Serve an immutable BOND frontend build and proxy same-origin API requests.
import http from "node:http";
import { createReadStream, promises as fs } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const MIME = {
  ".css": "text/css; charset=utf-8",
  ".gif": "image/gif",
  ".html": "text/html; charset=utf-8",
  ".ico": "image/x-icon",
  ".jpeg": "image/jpeg",
  ".jpg": "image/jpeg",
  ".js": "text/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".map": "application/json; charset=utf-8",
  ".pdf": "application/pdf",
  ".png": "image/png",
  ".svg": "image/svg+xml",
  ".txt": "text/plain; charset=utf-8",
  ".webp": "image/webp",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
};

const HOP_HEADERS = new Set([
  "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
  "te", "trailer", "transfer-encoding", "upgrade",
]);

function responseHeaders(headers) {
  const result = {};
  for (const [name, value] of Object.entries(headers)) {
    if (!HOP_HEADERS.has(name.toLowerCase()) && value !== undefined) result[name] = value;
  }
  return result;
}

async function serveFile(request, response, distRoot, pathname) {
  if (!["GET", "HEAD"].includes(request.method || "GET")) {
    response.writeHead(405, { Allow: "GET, HEAD", "Content-Type": "text/plain; charset=utf-8" });
    response.end("Method Not Allowed");
    return;
  }
  let decoded;
  try {
    decoded = decodeURIComponent(pathname);
  } catch {
    response.writeHead(400);
    response.end("Bad Request");
    return;
  }
  const requested = decoded === "/" ? "/index.html" : decoded;
  let target = path.resolve(distRoot, "." + requested);
  const relative = path.relative(distRoot, target);
  if (relative.startsWith("..") || path.isAbsolute(relative)) {
    response.writeHead(404);
    response.end("Not Found");
    return;
  }
  let stat;
  try {
    stat = await fs.stat(target);
  } catch {
    stat = null;
  }
  if (!stat?.isFile()) {
    if (path.extname(requested)) {
      response.writeHead(404);
      response.end("Not Found");
      return;
    }
    target = path.join(distRoot, "index.html");
    try {
      stat = await fs.stat(target);
    } catch {
      response.writeHead(404);
      response.end("Not Found");
      return;
    }
  }
  const headers = {
    "Content-Type": MIME[path.extname(target).toLowerCase()] || "application/octet-stream",
    "Content-Length": String(stat.size),
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": target.includes(`${path.sep}assets${path.sep}`)
      ? "public, max-age=31536000, immutable"
      : "no-cache",
  };
  response.writeHead(200, headers);
  if (request.method === "HEAD") {
    response.end();
    return;
  }
  const stream = createReadStream(target);
  stream.on("error", () => response.destroy());
  stream.pipe(response);
}

function proxyApi(request, response, target) {
  const upstreamUrl = new URL(request.url || "/", target.origin);
  const upstream = http.request({
    protocol: upstreamUrl.protocol,
    hostname: upstreamUrl.hostname,
    port: upstreamUrl.port,
    path: upstreamUrl.pathname + upstreamUrl.search,
    method: request.method,
    headers: {
      ...request.headers,
      host: target.host,
      "x-forwarded-host": request.headers.host || "",
      "x-forwarded-proto": "http",
    },
  }, upstreamResponse => {
    response.writeHead(
      upstreamResponse.statusCode || 502,
      responseHeaders(upstreamResponse.headers),
    );
    upstreamResponse.pipe(response);
  });
  upstream.on("error", () => {
    if (!response.headersSent) {
      response.writeHead(502, { "Content-Type": "text/plain; charset=utf-8" });
    }
    response.end("Bad Gateway");
  });
  request.pipe(upstream);
}

export function createStaticProxyServer({ distRoot, target, host = "127.0.0.1" }) {
  const base = path.resolve(distRoot);
  const upstream = new URL(target);
  if (upstream.protocol !== "http:" || !["127.0.0.1", "localhost", "[::1]"].includes(upstream.hostname)) {
    throw new Error("API target must be loopback HTTP");
  }
  return http.createServer((request, response) => {
    const url = new URL(request.url || "/", `http://${host}`);
    if (url.pathname.startsWith("/api/")) {
      proxyApi(request, response, upstream);
      return;
    }
    void serveFile(request, response, base, url.pathname);
  });
}

function argument(name, fallback) {
  const index = process.argv.indexOf(name);
  return index >= 0 && process.argv[index + 1] ? process.argv[index + 1] : fallback;
}

if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url))) {
  const distRoot = argument("--dist", "frontend/dist");
  const port = Number(argument("--port", "5183"));
  const target = argument("--target", "http://127.0.0.1:8871");
  const host = argument("--host", "127.0.0.1");
  const server = createStaticProxyServer({ distRoot, target, host });
  server.listen(port, host, () => {
    console.log(`BOND production frontend: http://${host}:${port}`);
  });
  const stop = () => server.close(() => process.exit(0));
  process.once("SIGINT", stop);
  process.once("SIGTERM", stop);
}
