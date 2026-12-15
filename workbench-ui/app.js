const $ = (id) => document.getElementById(id);
const kinds = {ein_notice: "EIN 通知", articles: "公司章程", statement: "信息申报", registration: "登记证书",
  application_notice: "申请通知", passport: "护照", license: "驾照", identity_uncertain: "证件待辨认", other: "待分类材料"};
const labels = {company: "公司法定名称", ein: "EIN", kind: "证件类型", holder: "持证人姓名",
  issue: "签发日期", expiry: "到期日期", address: "待核验公司地址", jurisdiction: "州别／签发机构", party: "人员归属线索"};
const selectedWhy = {
  company: "取登记或税号通知正文中可定位的法定名称。", ein: "取正文中唯一可定位的 EIN。",
  kind: "按原件抬头或机器可读标记区分驾照与护照。", holder: "使用同一证件中的姓氏与名字标签。",
  issue: "匹配签发字段标签及同一行或邻近区域。", expiry: "匹配到期字段标签及同一行或邻近区域。",
  address: "取公司地址标签下可定位的街道和城市州邮编。",
  jurisdiction: "使用登记机构或证件签发抬头。邮寄地址不用于判断注册州。",
  party: "取公司材料明确标注的人员姓名，归属需人工确认。"
};
const reasons = {
  expired: "证件已过期", term_exceeded: "证件有效期超过上限（护照 10 年／驾照 8 年）",
  issue_unreadable: "签发日期缺失或无法辨认", expiry_unreadable: "到期日期缺失或无法辨认",
  date_order: "日期顺序异常", issue_future: "签发日期晚于核验日", holder_review: "持证人姓名证据不足",
  identity_type_review: "证件类型无法确认", layout_unverified: "该证件版式未经验证，转人工",
  layout_unknown: "证件版式未经验证", no_usable_text: "未识别到可用正文", state_missing: "未找到明确州别证据",
  state_conflict: "州别证据冲突", state_unsupported: "该州的规则尚待验证", unclassified: "正文证据不足以分类",
  ownership_pending: "归属待复核", different_group: "属于本批次其他公司组", excluded_by_reviewer: "复核人员已排除",
  ein_conflict: "EIN 冲突，无法确认公司归属", insufficient_company_evidence: "公司证据不足以交叉确认",
  ein_and_filing: "EIN 通知与同名加州登记材料相互印证",
  independent_filings: "同名的两类独立加州登记材料相互印证，未匹配的 EIN 留待复核"
};
const routes = {company_ca: "加州公司规则", driver_ca: "加州驾照规则", passport_us: "美国护照规则",
  federal_ein: "联邦 EIN 规则", manual: "人工复核"};
const modes = {sample: "真实业务样例", folder: "本机上传", example: "合成材料", mixed: "合成混装与异常"};
const checks = {commercial: "商业地址", mixed: "混合用途", residential: "住宅地址", missing: "缺少 RDI",
  zip: "ZIP／城市州不一致", dpv: "DPV 未通过", usps: "缺少 USPS 标准化结果", actual: "真实回执"};
const outcomes = {pass: ["通过", "green"], fail: ["未通过", "red"], review: ["需复核", "amber"]};
const errors = {
  batch_missing: "批次已不可用", scan_interrupted: "识别被中断，请重新导入", scan_failed: "本机识别失败，请重新导入",
  no_supported_files: "此目录没有可用的 PDF、JPG、PNG、WebP、BMP、TIFF 或 TXT", invalid_upload: "文件名、路径或内容无法导入",
  too_many_files: "本批最多导入 80 份", upload_size_limit: "本批超过 64 MiB",
  review_reason_required: "请填写 3 至 400 字复核依据", proof_required: "请选择公司证明文件和有效页码或行号",
  group_unavailable: "请选择已确认归属的公司组", assignment_blocked: "该证件仍有异常，无法纳入档案",
  review_locked: "这份材料已入档或归属已由公司证据确认",
  approval_required: "请确认本次输出的范围和业务审批", archive_conflict: "同一档案编号已有输出，无法覆盖",
  case_number_required: "请输入 1 至 20 位数字作为档案编号", preview_required: "范围已变更，请重新预览再确认",
  archive_blocked: "原件或证件状态有变，已阻止输出",
  smarty_approval_required: "请确认这是一条获准外发的公司地址",
  company_address_unavailable: "该组没有唯一、可定位并可预填的公司地址",
  invalid_smarty_result: "请核对查询时间和单条 Smarty 响应格式",
  popup_blocked: "浏览器阻止了新标签页，请允许此本机页面打开标签页",
  connection: "暂时无法连接本机工作台", operation_failed: "操作失败，请重试"
};
const state = {history: [], batch: null, view: "materials", doc: null, group: null, filter: "all",
  field: null, detail: null, original: null, groupDetail: null, plan: null, receipt: null, smartyAddress: null,
  poll: null, run: 0, reveal: 0, busy: false, review: {}, archive: {type: "client", sequence: ""}};
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (char) =>
  ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[char]);
const dateLabel = (value) => value?.slice(0, 16).replace("T", " ") || "";
const badge = (label, cls = "") => '<span class="pill ' + cls + '">' + esc(label) + '</span>';
const message = (text, cls = "") => '<div class="notice ' + cls + '">' + esc(text) + '</div>';
const btn = (text, attrs, cls = "") => '<button type="button" class="button ' + cls + '" ' + attrs + '>' + text + '</button>';
const panel = (title, meta, content) => '<section class="panel"><header class="panel-head"><div><h2>' + title
  + '</h2>' + (meta ? '<p class="secondary muted">' + meta + '</p>' : "") + '</div></header>' + content + '</section>';
const body = (content) => '<div class="panel-body">' + content + '</div>';
const selectedDoc = () => state.batch?.documents.find((doc) => doc.id === state.doc);
const selectedGroup = () => state.batch?.groups.find((group) => group.id === state.group);
const path = (action = "", query = {}) => {
  const params = new URLSearchParams(Object.entries(query).filter(([,value]) => value !== undefined && value !== ""));
  return "/api/batches/" + state.batch.id + (action ? "/" + action : "") + (params.toString() ? "?" + params : "");
};

async function api(url, payload) {
  let response;
  try {
    response = await fetch(url, payload === undefined ? {} : {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)
    });
  } catch { throw Error("connection"); }
  const result = await response.json();
  if (!response.ok) throw Error(result.error || "operation_failed");
  return result;
}
function notify(text = "", style = "") {
  const node = $("notification");
  node.hidden = !text;
  node.className = "notice " + style;
  node.textContent = text;
}
function errorNotice(error) {
  notify(errors[error.message] || reasons[error.message] || errors.operation_failed, "red");
}
function mask() {
  Object.assign(state, {detail: null, original: null, field: null, groupDetail: null, plan: null, receipt: null, smartyAddress: null});
  state.reveal += 1;
}
function updateSelections() {
  if (!selectedDoc()) state.doc = state.batch.documents[0]?.id;
  if (!selectedGroup()) state.group = (state.batch.groups.find((item) => item.ready) || state.batch.groups[0])?.id;
}
function renderHistory() {
  $("history").innerHTML = state.history.map((item) => '<button class="history-item" type="button" data-batch="' + item.id
    + '" aria-current="' + (item.id === state.batch?.id) + '"><strong>' + esc(modes[item.mode]) + '</strong><span>'
    + esc(dateLabel(item.created)) + ' · ' + (item.status === "scanning" ? "识别中" : item.status === "failed" ? "失败" : item.count + " 份")
    + '</span></button>').join("");
}
async function refreshHistory() {
  state.history = await api("/api/batches");
  renderHistory();
}
async function selectBatch(id, polling = false) {
  const run = ++state.run;
  clearTimeout(state.poll);
  if (!polling) {
    mask();
    Object.assign(state, {view: "materials", doc: null, group: null, filter: "all", review: {}, archive: {type: "client", sequence: ""}});
    notify();
  }
  const batch = await api("/api/batches/" + id);
  if (run !== state.run) return;
  state.batch = batch;
  updateSelections();
  render();
  renderHistory();
  if (batch.status === "scanning") state.poll = setTimeout(() => {
    if (run === state.run) void selectBatch(id, true).catch(errorNotice);
  }, 800);
  else void refreshHistory().catch(errorNotice);
}

function render() {
  const batch = state.batch;
  const workspace = $("workspace");
  $("mask").disabled = !(state.detail || state.original || state.groupDetail || state.plan || state.receipt || state.smartyAddress);
  $("batch-status").hidden = !batch;
  $("stats").hidden = $("tabs").hidden = batch?.status !== "ready";
  if (!batch) {
    workspace.innerHTML = '<section class="welcome panel"><div><h2>上传文件夹，开始受理</h2><p>同一批次可以有多家公司。按正文识别州别，有证据的字段可以点击回到原件。</p>'
      + btn("上传文件夹", 'data-action="upload"', "primary") + '</div><ol><li>选取本机文件夹</li><li>核对分类与字段证据</li><li>预览公司目录并确认输出</li></ol></section>';
    return;
  }
  $("batch-caption").textContent = modes[batch.mode] + " · " + dateLabel(batch.created) + (batch.elapsed ? " · " + batch.elapsed + " 秒" : "");
  const status = {scanning: ["识别中", "blue"], failed: ["处理失败", "red"], ready: ["识别完成", "green"]}[batch.status];
  $("batch-status").textContent = status[0];
  $("batch-status").className = "pill " + status[1];
  if (batch.status !== "ready") {
    workspace.innerHTML = panel(status[0], "", '<div class="empty">'
      + esc(batch.status === "failed" ? (errors[batch.error] || errors.operation_failed) : "正在本机提取正文并选择识别规则") + '</div>');
    return;
  }
  const blocked = batch.documents.filter((doc) => doc.blocks.length || doc.error).length;
  $("stats").innerHTML = [["本批材料", batch.count], ["待复核", batch.pending], ["异常材料", blocked], ["已输出公司", batch.archived]]
    .map(([label, value], index) => '<div class="stat' + (index === 2 ? " alert" : "") + '"><span>' + label + '</span><b>' + value + '</b></div>').join("");
  for (const tab of $("tabs").querySelectorAll("button")) {
    tab.setAttribute("aria-current", tab.dataset.view === state.view ? "page" : "false");
  }
  workspace.innerHTML = state.view === "materials" ? renderMaterials() : state.view === "archive" ? renderArchive() : renderSmarty();
}
function docStatus(doc) {
  if (doc.review === "exclude") return badge("已排除");
  if (doc.error || doc.blocks.length) return badge("已拦截", "red");
  if (doc.assignment) return badge("证据支持归属", "green");
  if (doc.review === "assign") return badge("人工确认归属", "green");
  return badge("待复核", "amber");
}
function renderMaterials() {
  const batch = state.batch;
  const jurisdictions = Array.from(new Set(batch.documents.map((doc) => doc.routing.state).filter(Boolean))).sort();
  const options = [["all", "全部材料"], ["pending", "待复核"], ["blocked", "已拦截"],
    ...jurisdictions.map((stateCode) => [stateCode, stateCode + " · 州别／签发机构"]), ["unknown", "未明确州别"]];
  const docs = batch.documents.filter((doc) => {
    if (state.filter === "all") return true;
    if (state.filter === "pending") return !doc.assignment && !doc.review;
    if (state.filter === "blocked") return Boolean(doc.error || doc.blocks.length);
    if (state.filter === "unknown") return !doc.routing.state;
    return doc.routing.state === state.filter;
  });
  const counts = new Map();
  for (const doc of batch.documents) counts.set(doc.routing.rule, (counts.get(doc.routing.rule) || 0) + 1);
  const summary = '<div class="route-strip">' + Array.from(counts, ([rule,count]) =>
    '<span><b>' + count + '</b> ' + esc(routes[rule]) + '</span>').join("") + '</div>';
  const rows = docs.map((doc) => '<tr class="' + (state.doc === doc.id ? "selected" : "")
    + '"><td><button class="doc-button" type="button" data-doc="' + doc.id + '" aria-pressed="' + (state.doc === doc.id)
    + '">' + doc.id + ' <small>' + esc(doc.format.toUpperCase()) + '</small></button></td><td>' + esc(kinds[doc.kind])
    + '</td><td><span class="secondary">' + esc(doc.routing.state || "待核对") + '</span><small class="route-cell">'
    + esc(routes[doc.routing.rule]) + '</small></td><td>' + docStatus(doc) + '</td></tr>').join("");
  const list = '<section class="panel"><header class="panel-head"><div><h2>材料清单</h2><p class="secondary muted">' + docs.length
    + ' 份材料</p></div><label><span>筛选</span><select id="filter">' + options.map(([value,label]) =>
      '<option value="' + value + '"' + (state.filter === value ? " selected" : "") + '>' + label + '</option>').join("")
    + '</select></label></header><div class="list-scroll"><table><thead><tr><th>材料</th><th>类型</th><th>州别与规则</th><th>状态</th></tr></thead><tbody>'
    + (rows || '<tr><td colspan="4">没有符合条件的材料</td></tr>') + '</tbody></table></div></section>';
  const next = '<div class="flow-line"><span>查看州别与证据。确认每个公司组的输出范围后生成档案。</span>'
    + btn("查看公司分组", 'data-next="archive"', "primary") + '</div>';
  return next + summary + '<div class="split materials">' + list + (selectedDoc() ? renderDetail(selectedDoc()) : "") + '</div>';
}
function renderDetail(doc) {
  const kindFields = ["license", "passport", "identity_uncertain"].includes(doc.kind) ? ["kind", "holder", "issue", "expiry"]
    : ["ein_notice", "articles", "statement", "registration", "application_notice"].includes(doc.kind) ? ["company", "ein", "address"] : [];
  if (doc.fields.jurisdiction) kindFields.unshift("jurisdiction");
  if (doc.fields.party) kindFields.push("party");
  const ownGroup = doc.assignment && state.batch.groups.find((group) => group.id === doc.assignment);
  const rowAlerts = [...doc.blocks, ...(doc.error ? ["no_usable_text"] : [])];
  if (!rowAlerts.length && doc.routing.rule === "manual") rowAlerts.push(doc.routing.reason);
  const alerts = rowAlerts.map((code) => message(reasons[code], doc.blocks.includes(code) || doc.error ? "red" : "amber")).join("");
  const detail = state.detail;
  const fieldRows = kindFields.map((key) => {
    const field = detail?.fields[key];
    const hasSource = Boolean(doc.fields[key]);
    const value = field ? (key === "kind" ? kinds[field.value] : field.value) : "••••••";
    return '<div class="field"><div class="field-head"><b>' + labels[key] + '</b>' + (hasSource
      ? btn(state.field === key ? "收起证据" : "定位证据", 'data-field="' + key + '"', "text-button") : badge("待复核", "amber")) + '</div>'
      + (hasSource ? '<span class="field-value">' + esc(value) + '</span>' : "")
      + (state.field === key && field ? '<p class="secondary muted evidence-why">' + esc(selectedWhy[key]) + '</p>'
        + field.regions.map((ref,index) => evidence(doc.id, key, ref, index)).join("") : "") + '</div>';
  }).join("");
  return panel("证据与复核", esc(doc.id + " · " + (detail?.name || kinds[doc.kind])), body(alerts
    + '<div class="action-row">' + btn(detail ? "隐藏原值" : "显示原值与文件名", 'data-action="reveal"')
    + btn(state.original ? "关闭原件" : "查看原件", 'data-action="original"') + '</div>'
    + (fieldRows ? '<div class="fields">' + fieldRows + '</div>' : '<p class="secondary muted spaced">当前没有可定位的关键字段。</p>')
    + renderOriginal()
    + (ownGroup ? message(ownGroup.id + " · " + reasons[ownGroup.basis], "green") : renderReview(doc))));
}
function evidence(doc, key, row, index) {
  const isText = typeof row.location === "number";
  const coordinates = isText ? "" : row.location.map((value) => Math.round(value * 100) + "%").join(" / ");
  return '<div class="evidence"><div class="field-head"><strong>' + (isText ? "TXT 第 " + row.location + " 行" : "原件第 " + row.page + " 页")
    + '</strong>' + btn(isText ? "定位到该行" : "查看整页和框选位置",
      'data-original="' + row.page + '" data-index="' + index + '"', "text-button") + '</div>'
    + (isText ? "" : '<img loading="lazy" alt="该字段在原件中的区域" src="' + esc(path("crop", {id: doc, field: key, index}))
      + '"><small>区域 ' + esc(coordinates) + '</small>') + '</div>';
}
function renderOriginal() {
  const view = state.original;
  if (!view) return "";
  const previous = btn("上一页", 'data-original="' + (view.page - 1) + '"' + (view.page <= 1 ? " disabled" : ""));
  const next = btn("下一页", 'data-original="' + (view.page + 1) + '"' + (view.page >= view.pages ? " disabled" : ""));
  const content = view.image
    ? '<div class="page-image"><img alt="本机原件页" src="data:image/jpeg;base64,' + esc(view.image) + '">'
      + (Array.isArray(view.locator) ? '<svg class="page-locator" viewBox="0 0 1000 1000" preserveAspectRatio="none" aria-hidden="true"><rect x="'
        + Math.round(view.locator[0] * 1000) + '" y="' + Math.round(view.locator[1] * 1000) + '" width="'
        + Math.round((view.locator[2] - view.locator[0]) * 1000) + '" height="' + Math.round((view.locator[3] - view.locator[1]) * 1000)
        + '" fill="none" vector-effect="non-scaling-stroke"/></svg>' : "") + '</div>'
    : '<pre>' + view.lines.map(([line,text]) => '<span class="' + (view.locator === line ? "focus-line" : "") + '">'
      + esc(line + "  " + text) + '</span>').join("\n") + '</pre>';
  return '<div class="original"><div class="action-row">' + previous + '<span class="secondary">' + view.page + " / " + view.pages
    + '</span>' + next + '</div>' + content + '</div>';
}
function renderReview(doc) {
  if (doc.review) {
    const review = state.detail?.review;
    const locked = state.batch.groups.some((group) => group.archived && group.documents.includes(doc.id));
    return message((doc.review === "assign" ? "已确认归属" : "已排除材料") + (review ? " · " + review.reason : ""), "green")
      + (locked ? "" : btn("撤回复核", 'data-action="reset-review"'));
  }
  const readyGroups = state.batch.groups.filter((group) => group.ready && !group.archived);
  const canAssign = ["license", "passport"].includes(doc.kind) && !doc.blocks.length && !doc.error && readyGroups.length;
  const target = readyGroups.find((group) => group.id === state.review.group) || readyGroups[0];
  const proofOptions = target ? target.documents.map((id) => '<option value="' + id + '"' + (state.review.proof === id ? " selected" : "")
    + '>' + id + ' · ' + esc(kinds[state.batch.documents.find((doc) => doc.id === id).kind]) + '</option>').join("") : "";
  return '<div class="stack review-form"><h3>人工复核</h3><label>复核依据<textarea id="review-reason" maxlength="400" placeholder="说明证据冲突、确认归属或排除的原因">'
    + esc(state.review.reason || "") + '</textarea></label>'
    + (canAssign ? '<div class="review-grid"><label>归入公司组<select id="review-group">' + readyGroups.map((item) =>
      '<option value="' + item.id + '"' + (item.id === target.id ? " selected" : "") + '>' + item.id + '</option>').join("")
      + '</select></label><label>证明文件<select id="review-proof">' + proofOptions + '</select></label><label>页／TXT 行号<input id="review-location" type="number" min="1" value="'
      + esc(state.review.location || "") + '"></label></div><p class="secondary muted">在公司原件中核对持证人归属，再填写证明位置。</p>' : "")
    + '<div class="action-row">' + (canAssign ? btn("确认归属", 'data-action="assign"', "primary") : "")
    + btn("排除材料", 'data-action="exclude"', "danger") + '</div></div>';
}

function renderArchive() {
  const batch = state.batch;
  if (!batch.groups.length) return panel("公司归档", "", body(message("尚无可确认的公司名称。回到材料清单查看原文并复核。", "amber")
    + btn("返回材料", 'data-next="materials"')));
  const group = selectedGroup();
  const overview = panel("公司分组", "按可定位的正文证据归并", body('<div class="group-list">' + batch.groups.map((item) =>
    '<button type="button" class="button group" data-group="' + item.id + '" aria-current="' + (item.id === group.id) + '"><span><b>'
    + item.id + '</b><small>' + esc(reasons[item.basis]) + '</small></span>'
    + (item.archived ? badge("已输出", "green") : item.ready ? badge("可预览", "blue") : badge("待复核", "amber")) + '</button>').join("") + '</div>'));
  const name = state.groupDetail?.name || state.plan?.company || "••••••";
  const members = (group.ready ? group.documents : group.candidates).join("、");
  let detail = '<div class="archive-summary"><div><small>公司名称</small><strong>' + esc(name) + '</strong></div><div><small>州别</small><strong>'
    + esc(group.state || "待核对") + '</strong></div><div><small>材料</small><strong>' + esc(members) + '</strong></div></div>'
    + message(reasons[group.basis], group.ready ? "" : "amber") + btn("查看公司名称", 'data-action="group-name"', "text-button");
  if (!group.ready) {
    detail += '<div class="spaced">' + btn("返回材料查看来源", 'data-next="materials"') + '</div>';
  } else if (group.archived) {
    detail += '<div class="spaced">' + message("已生成 " + group.case_no + " / documents", "green")
      + (state.groupDetail?.output_path ? '<code class="output path">' + esc(state.groupDetail.output_path) + '</code>' : "")
      + btn("查看输出清单", 'data-action="preview"') + '</div>' + (state.plan ? renderPlan(true) : "");
  } else {
    const own = state.archive.type === "own";
    detail += '<form id="preview-form" class="stack spaced"><div class="review-grid"><label>公司类型<select id="case-type"><option value="client">客户公司（K）</option>'
      + '<option value="own"' + (own ? " selected" : "") + '>自有公司（Z）</option></select></label>'
      + (batch.has_sequence ? "" : '<label>本组档案编号<input id="case-sequence" maxlength="20" pattern="[0-9]{1,20}" inputmode="numeric" required value="'
        + esc(state.archive.sequence) + '"></label>') + '</div><div><button class="button primary" type="submit">预览目录和文件</button></div></form>'
      + (state.plan ? renderPlan(false) : "");
  }
  return '<div class="split archive">' + overview + panel("归档范围", esc(group.id), body(detail)) + '</div>';
}
function renderPlan(archived) {
  const plan = state.plan;
  const fileRows = plan.included.map((item) => '<li><b>' + item.id + '</b> ' + esc(item.name)
    + '<small class="route-cell">' + esc(item.file) + '</small></li>').join("");
  const heldRows = plan.excluded.map((item) => '<li><b>' + item.id + '</b> ' + esc(item.name)
    + '<small class="route-cell">' + esc(item.reasons.map((code) => reasons[code] || code).join(" · ")) + '</small></li>').join("");
  return '<div class="archive-plan"><div class="output path">' + esc(plan.number) + '/documents/</div><h3>纳入 ' + plan.included.length + ' 份</h3><ul>'
    + fileRows + '</ul><h3>未纳入 ' + plan.excluded.length + ' 份</h3><ul>' + (heldRows || '<li>无</li>') + '</ul>'
    + (archived ? "" : '<form id="archive-form" class="stack"><label class="check"><input type="checkbox" required id="approved">已取得业务确认，按上述范围生成本机档案</label>'
      + '<div><button type="submit" class="button primary">确认并输出标准目录</button></div></form>') + '</div>';
}
function renderSmarty() {
  const batch = state.batch;
  const actualAllowed = !["example", "mixed"].includes(batch.mode);
  const eligible = batch.groups.filter((group) => group.ready);
  const candidate = state.smartyAddress;
  const actual = actualAllowed && eligible.length ? '<form id="open-smarty" class="stack"><h3>真实地址</h3><label>公司组<select id="smarty-group">'
    + eligible.map((group) => '<option value="' + group.id + '"' + (candidate?.group === group.id ? " selected" : "") + '>' + group.id + '</option>').join("")
    + '</select></label><div>' + btn("查看待核验公司地址", 'data-action="smarty-address"') + '</div>'
    + (candidate ? '<div class="output"><small>地址来源 ' + esc(candidate.document) + '</small><div>'
      + esc(Object.values(candidate.address).join(", ")) + '</div></div>'
      + '<label class="check"><input id="smarty-authorized" type="checkbox" required>已确认这条地址属于公司并获准发给 Smarty</label>'
      + '<div><button class="button" type="submit">打开 Smarty 并预填</button></div>' : "")
    + '</form>' : "";
  const options = Object.entries(checks).filter(([key]) => key !== "actual").map(([key,label]) =>
    '<option value="' + key + '"' + (batch.smarty?.scenario === key ? " selected" : "") + '>' + label + '</option>').join("");
  const imports = batch.smarty_requests.length ? '<form id="result-smarty" class="stack"><h3>导入实际查询回执</h3><label>授权记录<select id="smarty-request">'
    + batch.smarty_requests.map((item) => '<option value="' + item.id + '">' + item.group + " · " + esc(dateLabel(item.opened_at)) + '</option>').join("")
    + '</select></label><label>实际查询时间（北京时间）<input id="smarty-time" type="datetime-local" step="1" required></label>'
    + '<label>Smarty 地址查询响应 JSON<textarea id="smarty-response" maxlength="80000" required></textarea></label>'
    + '<label class="check"><input id="smarty-queried" type="checkbox" required>已在 Smarty 完成此条查询，回执与本授权一致</label>'
    + '<div><button class="button" type="submit">保存回执并判定</button></div></form>' : "";
  const left = panel("地址核验", "只预填获准外发的公司地址", body(actual + imports
    + '<form id="smarty-form" class="stack"><h3>合成测试</h3><label>情景<select id="smarty-scenario">' + options
    + '</select></label><div><button class="button primary" type="submit">运行测试判定</button></div></form>'));
  const receipt = batch.smarty;
  const details = receipt ? message(receipt.simulated ? "合成测试 · 本次没有真实查询" : "真实查询 · 回执由复核人员从 Smarty 导入",
    receipt.simulated ? "amber" : "") + '<div class="action-row">' + badge(...outcomes[receipt.decision]) + '</div><div class="fields">'
    + Object.entries(receipt.checks).map(([key,passed]) => '<div class="field field-head"><b>' + esc(key) + '</b>'
      + badge(passed ? "通过" : "未通过", passed ? "green" : "red") + '</div>').join("")
    + '<div class="field field-head"><b>RDI</b>' + badge(receipt.rdi || "未返回", receipt.rdi === "Commercial" ? "green" : "amber")
    + '</div></div><p class="secondary muted">' + (receipt.query_time_utc ? "查询 " + esc(dateLabel(receipt.query_time_utc)) + ' UTC · ' : "")
    + "判定 " + esc(dateLabel(receipt.evaluated_at_utc)) + ' UTC</p>'
    + btn(state.receipt ? "隐藏凭证" : "查看判定凭证", 'data-action="receipt"', "text-button")
    + (state.receipt ? '<pre class="receipt">' + esc(JSON.stringify(state.receipt, null, 2)) + '</pre>' : "")
    : '<p class="muted">尚无查询回执。打开预填页仅记录授权和打开时间。</p>';
  return '<div class="split">' + left + panel("判定与凭证", "", body(details)) + '</div>';
}

async function privateLoad() {
  const version = state.reveal;
  const detail = await api(path("document", {id: state.doc}));
  if (version !== state.reveal) return false;
  state.detail = detail;
  return true;
}
async function openOriginal(page, locator) {
  const version = state.reveal;
  const row = await api(path("original", {id: state.doc, page}));
  if (version !== state.reveal) return;
  state.original = {...row, locator};
  render();
  document.querySelector(".focus-line")?.scrollIntoView({block: "nearest"});
}
async function refreshPlan() {
  const version = state.reveal;
  const data = await api(path("plan", {id: state.group, type: state.archive.type, sequence: state.archive.sequence}));
  if (version !== state.reveal) return;
  state.plan = data;
  render();
}
async function mutate(action, payload, done) {
  if (state.busy) return;
  state.busy = true;
  const active = state.batch.id;
  const button = document.activeElement;
  if (button instanceof HTMLButtonElement) button.disabled = true;
  try {
    const result = await api(path(action), payload);
    if (active !== state.batch.id) return;
    state.batch = result;
    mask();
    if (action === "review") state.review = {};
    if (action === "archive") {
      const version = state.reveal;
      const detail = await api(path("group", {id: state.group}));
      if (version === state.reveal) state.groupDetail = detail;
    }
    updateSelections();
    render();
    notify(done, "green");
    await refreshHistory();
  } finally {
    state.busy = false;
    if (button instanceof HTMLButtonElement && button.isConnected) button.disabled = false;
  }
}
async function selectUpload(mode, files) {
  if (state.busy) return;
  state.busy = true;
  $("import-dialog").close();
  notify("正在准备本机材料");
  try {
    const upload = mode === "folder" ? await packFolder(files) : {};
    const result = await api("/api/batches", {mode, ...upload});
    await selectBatch(result.id);
    await refreshHistory();
  } finally { state.busy = false; }
}
async function packFolder(input) {
  const files = [...input].filter((file) => /\.(pdf|jpe?g|png|txt)$/i.test(file.name));
  if (!files.length) throw Error("no_supported_files");
  if (files.length > 80) throw Error("too_many_files");
  if (files.reduce((size,file) => size + file.size, 0) > 64 * 1024 * 1024) throw Error("upload_size_limit");
  const result = [];
  for (const file of files) {
    const data = await new Promise((resolve,reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
      reader.onerror = () => reject(Error("invalid_upload"));
      reader.readAsDataURL(file);
    });
    result.push({path: file.webkitRelativePath.split("/").slice(1).join("/"), data});
  }
  return {name: files[0].webkitRelativePath.split("/")[0], files: result};
}
async function onClick(event) {
  const button = event.target.closest("button");
  if (!button || button.disabled) return;
  const {action, view, next, batch, doc, group, field, original, index, import: mode} = button.dataset;
  if (button.id === "new" || action === "upload") $("import-dialog").showModal();
  else if (button.id === "pick-folder") $("folder").click();
  else if (button.id === "refresh") await refreshHistory();
  else if (button.id === "mask") { mask(); render(); }
  else if (mode) await selectUpload(mode);
  else if (batch) await selectBatch(batch);
  else if (view || next) { state.view = view || next; mask(); notify(); render(); }
  else if (doc) { if (state.doc !== doc) state.review = {}; state.doc = doc; mask(); notify(); render(); }
  else if (group) { state.group = group; state.archive = {type: "client", sequence: ""}; mask(); notify(); render(); }
  else if (field) {
    if (!state.detail && !(await privateLoad())) return;
    state.field = state.field === field ? null : field;
    render();
  } else if (original) {
    await openOriginal(Number(original), index === undefined ? undefined : state.detail?.fields[state.field]?.regions[Number(index)]?.location);
  } else if (action === "reveal") {
    if (state.detail) mask(); else await privateLoad();
    render();
  } else if (action === "original") {
    if (state.original) { state.original = null; render(); } else await openOriginal(1);
  } else if (action === "group-name") {
    const version = state.reveal;
    const result = await api(path("group", {id: state.group}));
    if (version === state.reveal) { state.groupDetail = result; render(); }
  } else if (action === "preview") await refreshPlan();
  else if (action === "smarty-address") {
    const group = $("smarty-group").value;
    const version = state.reveal;
    const candidate = await api(path("smartyaddress", {id: group}));
    if (version === state.reveal && $("smarty-group")?.value === group) {
      state.smartyAddress = {...candidate, group};
      render();
    }
  }
  else if (action === "receipt") {
    const version = state.reveal;
    const result = state.receipt ? null : await api(path("receipt"));
    if (version === state.reveal) { state.receipt = result; render(); }
  } else if (["assign", "exclude", "reset-review"].includes(action)) {
    await mutate("review", {document: state.doc, decision: action === "reset-review" ? "reset" : action,
      reason: $("review-reason")?.value, group: $("review-group")?.value, proof_document: $("review-proof")?.value,
      proof_location: Number($("review-location")?.value)}, "复核结果已保存");
  }
}
async function openSmarty() {
  if (state.busy) return;
  if (state.smartyAddress?.group !== $("smarty-group").value) throw Error("smarty_approval_required");
  const launched = window.open("about:blank", "_blank");
  if (!launched) throw Error("popup_blocked");
  launched.opener = null;
  const endpoint = path("smartyopen");
  const active = state.batch.id;
  state.busy = true;
  try {
    const response = await api(endpoint, {group: $("smarty-group").value, approved: $("smarty-authorized").checked,
      revision: state.smartyAddress.revision});
    const link = new URL(response.url);
    if (link.origin !== "https://www.smarty.com" || link.pathname !== "/products/single-address") throw Error("operation_failed");
    launched.location.replace(link.href);
    const batch = await api("/api/batches/" + active);
    if (active === state.batch.id) {
      state.batch = batch;
      mask();
      render();
      notify("已打开预填页，实际查询后可导入回执", "green");
    }
  } catch (error) { launched.close(); throw error; }
  finally { state.busy = false; }
}
function rememberInput(event) {
  const input = event.target;
  if (input.id === "review-reason") state.review.reason = input.value;
  if (input.id === "review-location") state.review.location = input.value;
  if (input.id === "review-proof") state.review.proof = input.value;
  if (input.id === "case-sequence" || input.id === "case-type") {
    state.archive[input.id === "case-type" ? "type" : "sequence"] = input.value;
    if (state.plan) {
      state.plan = null;
      document.querySelector(".archive-plan")?.remove();
      $("mask").disabled = !state.groupDetail;
    }
  }
}
document.addEventListener("click", (event) => void onClick(event).catch(errorNotice));
document.addEventListener("input", rememberInput);
document.addEventListener("change", (event) => {
  rememberInput(event);
  const input = event.target;
  if (input.id === "folder") {
    const files = [...input.files];
    input.value = "";
    if (files.length) void selectUpload("folder", files).catch(errorNotice);
  } else if (input.id === "filter") { state.filter = input.value; render(); }
  else if (input.id === "review-group") { state.review.group = input.value; state.review.proof = ""; render(); }
  else if (input.id === "smarty-group") {
    const chosen = input.value;
    state.smartyAddress = null;
    render();
    $("smarty-group").value = chosen;
  }
});
document.addEventListener("submit", (event) => {
  const id = event.target.id;
  if (!["preview-form", "archive-form", "smarty-form", "open-smarty", "result-smarty"].includes(id)) return;
  event.preventDefault();
  if (id === "preview-form") void refreshPlan().catch(errorNotice);
  else if (id === "archive-form") void mutate("archive", {group: state.group, case_type: state.archive.type,
    sequence: state.archive.sequence, revision: state.plan?.revision, confirmed: $("approved").checked}, "已生成本机标准目录").catch(errorNotice);
  else if (id === "smarty-form") void mutate("smarty", {scenario: $("smarty-scenario").value}, "测试凭证已保存").catch(errorNotice);
  else if (id === "open-smarty") void openSmarty().catch(errorNotice);
  else {
    let response;
    try { response = JSON.parse($("smarty-response").value); } catch { errorNotice(Error("invalid_smarty_result")); return; }
    void mutate("smartyresult", {request: $("smarty-request").value, query_time: $("smarty-time").value,
      queried: $("smarty-queried").checked, response}, "已保存实际查询回执").catch(errorNotice);
  }
});
async function start() {
  render();
  await refreshHistory();
  if (state.history.length) await selectBatch(state.history[0].id);
}
void start().catch(errorNotice);
