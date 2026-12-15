// 验证旧目录补位、历史识别键以及来源评分，避免新布局隐藏已存的字段。
import assert from "node:assert/strict";
import { test } from "node:test";
import { archiveFieldGroups, fieldConfidence } from "../src/bond/archive-fields.ts";

test("旧版全部字段按原分组补位，兼容实时识别与历史字段键", () => {
  const populated = { key: "officer.name", group: "officer", label: "持证人姓名",
    value: "SYNTHETIC NAME", kind: "text", sensitive: true };
  const [company, person, contact, witness, extra] = archiveFieldGroups([
    populated,
    { key: "company.address", group: "company", label: "待核验公司地址", value: "SYNTHETIC ADDRESS" }
  ]);
  assert.deepEqual([company, person, contact, witness].map(group => group.fields.length), [18, 17, 3, 17]);
  assert.equal(company.fields.find(field => field.key === "company.name").required, true);
  assert.equal(company.fields.find(field => field.key === "company.principal_address").kind, undefined);
  assert.deepEqual(person.fields[0], { ...populated, group: "person", label: "姓名", required: true });
  assert.equal(person.populated, 1);
  assert.equal(extra.fields[0].key, "company.address");

  const groups = archiveFieldGroups([populated,
    { key: "person.full_name", group: "person", label: "姓名", value: "OTHER SYNTHETIC NAME" }]);
  assert.equal(groups[1].fields[0].value, "OTHER SYNTHETIC NAME");
  assert.equal(groups[4].fields[0].value, "SYNTHETIC NAME");
});

test("独立同值原件递减加分，重复扫描、多行和双引擎只计一次", () => {
  const field = { key: "company.name", value: "Synthetic LLC", method: "local_ocr",
    sources: [{ document_id: 1, line: 3, evidence_id: "A", quality: "strong" }] };
  const withSources = (...sources) => fieldConfidence({ ...field, sources: [...field.sources, ...sources] });
  assert.equal(withSources().score, 88);
  const second = { document_id: 2, line: 5, evidence_id: "B", quality: "strong" };
  const third = { document_id: 3, page: 3, bbox: [.2, .2, .4, .3], evidence_id: "C", quality: "strong" };
  assert.deepEqual([withSources(second).score, withSources(second).sources, withSources(second, third).score], [92, 2, 94]);
  assert.equal(withSources({ ...second, evidence_id: "A" }, { ...second, line: 6, evidence_id: "A" }).score, 88);
  assert.equal(withSources({ filename: "synthetic", evidence_id: "alias", quality: "strong" }).sources, 1);
  const weaker = Array.from({ length: 20 }, (_, i) => ({ document_id: i, line: 1, evidence_id: "W" + i, quality: "weak" }));
  assert.ok(fieldConfidence({ ...field, sources: weaker }).score < withSources().score);
  assert.deepEqual(fieldConfidence({ ...field, status: "conflict", confidence: 0.98 }), { label: "待复核" });
  assert.deepEqual(fieldConfidence({ ...field, status: "ownership_review" }), { label: "待复核" });
  assert.deepEqual(fieldConfidence({ ...field, value: "", status: "unextracted" }), { label: "规则未覆盖" });
  assert.deepEqual(fieldConfidence({ ...field, value: "", status: "not_present" }), { label: "材料明确无此值" });
  assert.deepEqual(fieldConfidence({ ...field, method: "manual" }), { label: "人工确认" });
  assert.equal(fieldConfidence({ ...field, sources: [{ document_id: 1, line: 3 }] }).score, 65);
  assert.deepEqual([fieldConfidence({ ...field, confidence: 0.81 }).score,
    fieldConfidence({ ...field, confidence: 0.81 }).modelScore], [88, 81]);
});
