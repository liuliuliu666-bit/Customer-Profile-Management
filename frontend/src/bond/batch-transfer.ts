// 校验批传文件并传输缺失分片。会话、持久化和跳过决定由调用方管理。
// 服务端回执不明确时中止文件提交，避免误记已上传。
import { sha256 } from "@noble/hashes/sha256";
import { bytesToHex } from "@noble/hashes/utils";
import type { BatchFile } from "./batch-types";
import type { createBondApi } from "./contract";

const digestBlockSize = 8 * 1024 * 1024;
const readyFiles = new Set(["uploaded", "finalized", "problem", "skipped", "missing"]);
export const fileHasIssue = (file: BatchFile) => ["problem", "skipped", "missing"].includes(file.status);
export const fileIsReady = (file: BatchFile) => readyFiles.has(file.status);

// Only a typed, explicitly skippable rejection for this file can advance the batch.
// Old integrity, status and quota errors do not carry this acknowledgement.
export function skippableFileReason(error: unknown, fileToken: string) {
  const { status, detail } = (error ?? {}) as { status?: number; detail?: {
    code?: string; file_token?: string; can_skip?: boolean; message?: string;
  } };
  return (status === 400 || status === 422) && detail?.code === "upload_file_rejected" &&
    detail.file_token === fileToken && detail.can_skip === true && typeof detail.message === "string"
    ? detail.message.trim() : "";
}

export function checkSkippedFile(file: BatchFile | undefined, token: string) {
  if (file?.token !== token || file.status !== "skipped") throw new Error("服务端未确认跳过文件，已暂停批次。");
  return file;
}

export async function sha256Hex(blob: Blob) {
  const bytes = new Uint8Array(await blob.arrayBuffer());
  if (globalThis.crypto?.subtle) return bytesToHex(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)));
  return bytesToHex(sha256(bytes));
}

export async function fileDigest(blob: Blob, signal?: AbortSignal, progress?: (bytes: number) => void) {
  const digest = sha256.create();
  for (let offset = 0; offset < blob.size; offset += digestBlockSize) {
    signal?.throwIfAborted();
    digest.update(new Uint8Array(await blob.slice(offset, offset + digestBlockSize).arrayBuffer()));
    signal?.throwIfAborted();
    progress?.(Math.min(blob.size, offset + digestBlockSize));
  }
  signal?.throwIfAborted();
  return bytesToHex(digest.digest());
}

export async function verifyBatchFiles(matched: Map<string, { file: File; remote: BatchFile }>,
  previous: Record<string, string>, signal?: AbortSignal,
  progress?: (name: string, doneFiles: number, doneBytes: number, totalFiles: number, totalBytes: number) => void) {
  const digests: Record<string, string> = { ...previous };
  const entries = [...matched].filter(([, { remote }]) => !fileHasIssue(remote));
  const totalBytes = entries.reduce((sum, [, { file }]) => sum + file.size, 0);
  let doneBytes = 0;
  for (let index = 0; index < entries.length; index++) {
    const [token, { file, remote }] = entries[index];
    progress?.(remote.relative_path, index, doneBytes, entries.length, totalBytes);
    const known = previous[token] || remote.sha256 || "";
    if ((remote.uploaded_bytes > 0 || remote.uploaded_chunks > 0) && !known) {
      throw new Error("缺少已上传文件的校验记录，无法安全续传：" + remote.relative_path);
    }
    const digest = await fileDigest(file, signal, bytes =>
      progress?.(remote.relative_path, index, doneBytes + bytes, entries.length, totalBytes));
    if ((known && digest !== known) || (remote.sha256 && digest !== remote.sha256)) {
      throw new Error("文件内容与原批次不一致（SHA-256）：" + remote.relative_path);
    }
    digests[token] = digest;
    doneBytes += file.size;
    progress?.(remote.relative_path, index + 1, doneBytes, entries.length, totalBytes);
  }
  return digests;
}

function wait(ms: number, signal?: AbortSignal) {
  signal?.throwIfAborted();
  return new Promise<void>((resolve, reject) => {
    const abort = () => { clearTimeout(timer); reject(signal?.reason); };
    const timer = setTimeout(() => { signal?.removeEventListener("abort", abort); resolve(); }, ms);
    signal?.addEventListener("abort", abort, { once: true });
  });
}

type ChunkClient = Pick<ReturnType<typeof createBondApi>, "getUploadFile" | "putUploadChunk" | "completeUploadFile">;
export async function uploadBatchFile(client: ChunkClient, batch: string, remote: BatchFile, local: File, options: {
  signal?: AbortSignal; concurrency?: number; expectedDigest?: string; progress?: (loaded: number) => void; sleeper?: typeof wait;
} = {}) {
  const { signal, progress, expectedDigest, sleeper = wait } = options;
  function checkFile(file: BatchFile) {
    if (file?.token !== remote.token || !fileIsReady(file)) throw new Error("服务端未确认文件处理结果，已暂停批次。");
    if (expectedDigest && !fileHasIssue(file) && file.sha256 !== expectedDigest) {
      throw new Error("合并后的文件 SHA-256 与本地不一致：" + file.relative_path);
    }
    return file;
  }
  const concurrency = Math.max(1, Math.min(8, options.concurrency ?? 6));
  if (local.size !== remote.size) throw new Error("文件大小已变化：" + local.name);
  const { file: status } = await client.getUploadFile(batch, remote.token, signal);
  if (status?.token !== remote.token) throw new Error("服务端未返回当前文件的状态，已暂停批次。");
  if (fileIsReady(status)) return checkFile(status);
  if (!Array.isArray(status.missing_chunks) || !status.chunk_size) throw new Error("后端未返回有效的分片状态");
  const missing = [...status.missing_chunks];
  let uploaded = status.uploaded_bytes;
  let cursor = 0;
  let failure: unknown;
  let finished: BatchFile | undefined;
  progress?.(uploaded);

  async function worker() {
    while (!failure && cursor < missing.length) {
      const index = missing[cursor++];
      try {
        signal?.throwIfAborted();
        const start = index * status.chunk_size;
        const part = local.slice(start, Math.min(local.size, start + status.chunk_size));
        const hash = await sha256Hex(part);
        for (let attempt = 0; ; attempt++) {
          signal?.throwIfAborted();
          try {
            const { file: received } = await client.putUploadChunk(batch, remote.token, index, part, hash, signal);
            if (received?.token !== remote.token || !received.completed_chunks?.includes(index)) {
              throw new Error("服务端未确认接收分片，已暂停批次。");
            }
            if (fileIsReady(received)) finished = received;
            break;
          } catch (error) {
            const { status: code, message } = (error ?? {}) as { status?: number; message?: string };
            const retry = code !== undefined && code !== 507 && message !== "BOND 后端未返回预期的 JSON 响应" &&
              (code === 0 || code === 408 || code === 429 || code >= 500);
            if (signal?.aborted || !retry || attempt >= 4) throw error;
            await sleeper(Math.min(15000, 1000 * 2 ** attempt), signal);
          }
        }
        uploaded += part.size;
        progress?.(Math.min(uploaded, local.size));
      } catch (error) {
        if (!failure || (skippableFileReason(failure, remote.token) && !skippableFileReason(error, remote.token))) failure = error;
      }
    }
  }

  await Promise.all(Array.from({ length: Math.min(concurrency, missing.length) }, worker));
  signal?.throwIfAborted();
  if (failure && !finished) throw failure;
  // 最后一个分片会由服务端就地合并并返回终态，单分片文件无需再发一次 complete。
  if (finished) return checkFile(finished);
  return checkFile((await client.completeUploadFile(batch, remote.token, signal)).file);
}
