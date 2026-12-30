// 5182 固定分拣回执，用于演示界面、会话、版本与导出确认。无材料上传或文件写入。
import { randomUUID } from "node:crypto";

const names = ["EXAMPLE COAST LLC", "NORTH RIDGE LLC"];
const types = { ein_notice: "ein", articles: "公司章程", statement: "信息申报表", registration: "公司登记",
  application_notice: "申请通知书", license: "法人驾照正面", passport: "法人护照", contact_note: "联系方式",
  credit_report: "法人信誉报告", person_photo: "法人照片", other: "其他材料",
  license_back: "法人驾照反面", ssn_record: "ssn", search_capture: "查重",
  address_check: "地址查验", street_view: "地址街景" };
const day = () => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Shanghai", year: "numeric",
  month: "2-digit", day: "2-digit" }).format(new Date()).replaceAll("-", "");
const doc = (id, path, kind, status, group, name, reason) => ({
  id, path, kind, status, group, reason, size: 40, pages: 1, last_line: 1, sha256: "simulated",
  fields: name ? { company: { value: name, regions: [{ page: 1, location: 1 }] } } : {}
});

function sample(owner) {
  return { id: randomUUID().replaceAll("-", ""), owner, status: "ready", version: 1, created: new Date().toISOString(),
    elapsed_ms: 0, scanned: 3, mock: true,
    groups: names.map((name, i) => ({ id: "C00" + (i + 1), name, basis: "ein_and_filing", proofs: ["D000" + (i + 1)],
      ein_name: name, ein_name_status: "ok",
      ein_evidence: [{ document_id: "D000" + (i + 1), page: 1, location: 1 }] })),
    documents: [doc("D0001", "Company-A/registration/articles.txt", "articles", "suggested", "C001", names[0], "suggested"),
      doc("D0002", "Company-B/registration/business.txt", "articles", "suggested", "C002", names[1], "suggested"),
      doc("D0003", "Current-driver-license.txt", "license", "pending", null, "", "identity_requires_link"),
      { id: "D0004", path: ".DS_Store", size: 0, status: "excluded", reason: "hidden_file", fields: {} }]
  };
}

function result(batch) {
  const { owner, documents, ...details } = batch;
  const counts = Object.fromEntries(["waiting", "stored", "suggested", "confirmed", "pending", "excluded", "failed"]
    .map(status => [status, documents.filter(doc => doc.status === status).length]));
  return { ...details, documents, counts: { total: documents.length, ...counts } };
}

async function payload(request) {
  let content = "";
  for await (const chunk of request) {
    content += chunk;
    if (content.length > 8192) throw new Error("payload");
  }
  return JSON.parse(content);
}

function preview(batch, input) {
  const group = batch.groups.find(item => item.id === input.group);
  if (!group || group.export) return;
  const company = group.ein_name;
  if (!company || group.ein_name_status !== "ok") return;
  // 目录名 = 日期 + 两位当日序号（01 起）+ 公司法定名，与后端标准导出一致。
  const folder = day() + "01" + company;
  const counts = {};
  const included = batch.documents.filter(item => item.group === group.id).map(item => {
    counts[item.kind] = (counts[item.kind] || 0) + 1;
    const suffix = item.path.includes(".") ? "." + item.path.split(".").pop().toLowerCase() : "";
    const order = counts[item.kind] > 1 ? String(counts[item.kind]) : "";
    return { id: item.id, path: item.path, file: `${company}——${types[item.kind] || "其他材料"}${order}${suffix}` };
  });
  if (!included.length) return;
  const pending = batch.documents.filter(item => item.status === "pending");
  const excluded = batch.documents.filter(item => item.status === "excluded" || (item.group && item.group !== group.id))
    .map(item => ({ ...item, reason: item.group ? "different_group" : item.reason }));
  return { revision: [batch.id, batch.version, group.id, folder].join(":"), company,
    folder, exported_on: day(), directory: folder, included, pending, excluded };
}

export function mockSortingRoutes() {
  const batches = new Map();
  return async (request, respond, user, url) => {
    const send = (status, detail) => respond(status, { detail });
    const [, , , id, action, key] = url.pathname.split("/");
    if (!id && request.method === "GET") return respond(200, { items: [...batches.values()]
      .filter(batch => batch.owner === user.id).reverse().map(({ id: batchId, status, version, created, scanned, elapsed_ms, documents }) =>
        ({ id: batchId, status, version, created, scanned, elapsed_ms, counts: { total: documents.length } })) });
    if (id === "demo" && request.method === "POST") {
      const batch = sample(user.id);
      batches.set(batch.id, batch);
      return respond(201, { batch: result(batch) });
    }
    const batch = batches.get(id);
    if (!batch || batch.owner !== user.id) return send(404, "模拟批次不存在");
    if (request.method === "GET") {
      if (!action) return respond(200, { batch: result(batch) });
      if (action === "reconciliation") {
        const { counts, scanned, elapsed_ms, documents } = result(batch);
        return respond(200, { mock: true, counts, scanned, elapsed_ms,
          documents: documents.map(({ id, path, status, group, reason }) =>
            ({ id, path, status, reason, company: batch.groups.find(item => item.id === group)?.name || null })) });
      }
      if (action === "evidence") {
        const item = batch.documents.find(doc => doc.id === key && doc.pages);
        if (!item) return send(404, "没有模拟证据");
        return respond(200, { page: 1, pages: 1, lines: [[1, "模拟证据 · " + (item.fields.company?.value || "待核对证件关联")]] });
      }
      if (action === "manifests") {
        const group = batch.groups.find(item => item.id === key && item.export);
        return group ? respond(200, { mock: true, folder: group.export.folder, documents: group.export.documents })
          : send(404, "模拟清单不存在");
      }
    }
    if (request.method !== "POST") return send(404, "模拟操作不存在");
    const input = await payload(request);
    if (input.version !== batch.version) return send(409, "模拟清单已变化，请重新核对");
    if (action === "review") {
      const item = batch.documents.find(doc => doc.id === input.document && doc.sha256);
      if (!item || batch.groups.some(group => group.id === item.group && group.export)) return send(409, "模拟材料已锁定");
      const group = batch.groups.find(option => option.id === input.group && !option.export);
      if (input.decision !== "reset" && (!input.reason || input.reason.trim().length < 3)) return send(400, "请输入复核理由");
      if (input.decision === "reset") Object.assign(item, sample(batch.owner).documents.find(row => row.id === item.id), { review: null });
      else if (input.decision === "exclude" || (input.decision === "assign" && group?.proofs.includes(input.proof_document))) {
        const assigned = input.decision === "assign";
        Object.assign(item, { group: assigned ? group.id : null, status: assigned ? "confirmed" : "excluded",
          review: { by: user.username, at: new Date().toISOString(), reason: input.reason, decision: input.decision } });
      } else return send(400, "请选择模拟公司证明");
      batch.version++;
      return respond(200, { batch: result(batch) });
    }
    const plan = preview(batch, input);
    if (!plan) return send(409, "请核对模拟公司和 EIN 主体名称");
    if (action === "preview") return respond(200, { plan });
    if (action === "export") {
      if (!input.confirmed || input.revision !== plan.revision) return send(409, "请重新确认模拟导出预览");
      batch.groups.find(group => group.id === input.group).export = { folder: plan.folder,
        path: "模拟路径/" + plan.directory, exported_on: plan.exported_on,
        count: plan.included.length, documents: plan.included };
      batch.version++;
      return respond(200, { batch: result(batch) });
    }
    return send(404, "模拟操作不存在");
  };
}
