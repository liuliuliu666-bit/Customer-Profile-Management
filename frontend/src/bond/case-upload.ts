import type { CaseJobs, CaseUploadResult, MaterialRole, RecognitionJob } from "./contract";

export const validCaseNumber = (value: string) => !value || /^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$/.test(value);

export function sampleMaterial(role: MaterialRole) {
  const header = "BOND SYNTHETIC SAMPLE — 合成样例\n";
  return role === "witness"
    ? new File([header, "Witness material for workflow demonstration only.\n"], "BOND-合成见证材料.txt", { type: "text/plain" })
    : new File([header, "Company legal name: BOND SYNTHETIC ORCHARD LLC\nFormation state: CA\n"],
      "BOND-合成公司材料.txt", { type: "text/plain" });
}

export function activeRecognition(job?: RecognitionJob | null) {
  return job?.status === "queued" || job?.status === "running";
}

export function selectRecognitionJob({ active, items }: CaseJobs, expected?: number) {
  const isRecognition = (job: RecognitionJob) => ["recognize", "reprocess"].includes(job.kind || "recognize");
  const candidates = items.filter(isRecognition);
  const activeJob = active && isRecognition(active) ? active : undefined;
  if (expected !== undefined) return candidates.find(job => job.id === expected) ?? (activeJob?.id === expected ? activeJob : undefined);
  return candidates.find(activeRecognition) ?? activeJob ?? candidates[0];
}

export type UploadReceipt = Pick<CaseUploadResult, "job" | "upload">;

// Hand the write result to the next route without storing document data in browser history.
let pending: { caseNo: string; epoch: number; receipt: UploadReceipt } | undefined;
export function handOffUpload(caseNo: string, epoch: number, { upload, job }: UploadReceipt) {
  pending = { caseNo, epoch, receipt: { upload, job } };
}

export function takeUpload(caseNo: string, epoch: number) {
  const saved = pending;
  pending = undefined;
  if (saved?.caseNo === caseNo && saved.epoch === epoch) return saved.receipt;
}
