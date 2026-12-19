import test from "node:test";
import assert from "node:assert/strict";
import { createBondApi } from "../src/bond/contract.ts";
import { candidateGroupLabel, candidateReasonLabel, mergedVariantLabel, variantKindLabel } from "../src/bond/candidate-review.ts";

test("candidate labels distinguish conflict scope, OCR variants and model recommendations", () => {
  assert.equal(candidateReasonLabel("document_subject_conflict"), "单文件歧义");
  assert.equal(candidateReasonLabel("cross_document_subject_conflict"), "跨文件主体冲突");
  assert.equal(candidateReasonLabel("registry_conflict"), "登记号/州互斥");
  assert.equal(variantKindLabel("ocr_variant"), "OCR 变体，已合并");
  assert.equal(candidateGroupLabel({ status: "conflict", agent_recommended: true }), "模型建议");
  assert.equal(candidateGroupLabel({ status: "low_confidence", agent_recommended: false }), "低置信候选");
  assert.equal(mergedVariantLabel({ variants: [
    { value: "ALPHA LLC", sources: [] },
    { value: "ALPHA L.L.C.", variant_kind: "format_variant", sources: [] },
  ] }), "采用并合并格式变体");
  assert.equal(mergedVariantLabel({ variants: [
    { value: "B0ND LLC", sources: [] },
    { value: "BOND LLC", variant_kind: "ocr_variant", sources: [] },
  ] }), "采用并合并 OCR 变体");
});

test("manual candidate adoption sends group metadata without changing the default PATCH body", async () => {
  let request;
  const client = createBondApi(async (path, options) => {
    request = [path, options.method, options.body];
    return Response.json({ case: { case_no: "K-01" } });
  }, () => undefined);
  await client.updateField("K-01", "company.name", "ALPHA HOLDINGS LLC", undefined, {
    candidate_group: "ALPHAHOLDINGSLLC",
    candidate_value: "ALPHA HOLDINGS LLC",
    merge_variants: true,
  });
  assert.deepEqual(request, [
    "/api/cases/K-01/fields/company.name",
    "PATCH",
    JSON.stringify({
      value: "ALPHA HOLDINGS LLC",
      candidate_group: "ALPHAHOLDINGSLLC",
      candidate_value: "ALPHA HOLDINGS LLC",
      merge_variants: true,
    }),
  ]);
});
