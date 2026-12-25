import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { createBondApi, evidenceTime, evidenceDisplayStatus, menuFor, routeAfterLogin } from "../src/bond/contract.ts";

const addressSource = readFileSync(new URL("../src/bond/AddressReview.vue", import.meta.url), "utf8");

test("Smarty keeps the original evidence separately from the downloadable delivery card", () => {
  assert.match(addressSource, /metadata\.summary_available/);
  assert.match(addressSource, /download="Smarty.png"/);
  assert.match(addressSource, /查看完整核验图/);
});

test("street view distinguishes unmatched places before missing street entry", () => {
  assert.match(addressSource, /metadata\.place_matched === false[\s\S]*地图地点未匹配[\s\S]*v-else-if="[^"]*metadata\.street_entry === false/);
  assert.match(addressSource, /group\.latest\.document_id && group\.latest\.metadata\.panorama === true &&\s*!group\.latest\.metadata\.street_rule">旧版街景/);
});

test("address review is in the shared menu for every signed-in role", () => {
  assert.ok(menuFor({ id: 1, username: "staff", role: "user" }).some(item => item.path === "/address-reviews"));
  assert.ok(menuFor({ id: 2, username: "admin", role: "admin" }).some(item => item.path === "/address-reviews"));
});

test("address review direct case link survives the login redirect", () => {
  assert.equal(routeAfterLogin("/address-reviews?case=K123", { id: 1, username: "staff", role: "user" }),
    "/address-reviews?case=K123");
});

test("address evidence opens automatically and renders large images inline", () => {
  assert.match(addressSource, /loadedEvidence\?\.auto_start/);
  assert.match(addressSource, /class="evidence-image-frame"/);
  assert.match(addressSource, /loading="eager"/);
  assert.match(addressSource, /aspect-ratio:16\/10/);
  assert.match(addressSource, /needs_login/);
  assert.match(addressSource, /needs_network/);
  assert.match(addressSource, /addressChallengeCommand/);
  assert.match(addressSource, /"重试" \+ group\.label/);
  assert.match(addressSource, /已完成验证，继续此档/);
  assert.match(addressSource, /setAddressEvidenceAuto/);
  assert.match(addressSource, /自动采集已关闭/);
  assert.match(addressSource, /主体核验/);
  assert.match(addressSource, /subjectDecision/);
  assert.match(addressSource, /subject_linkage/);
  assert.match(addressSource, /公司 Officers/);
  assert.match(addressSource, /person_evidence_version/);
  assert.match(addressSource, /subjectMeta\.value\.officers_url/);
  assert.match(addressSource, /role_policy_version_id/);
  assert.match(addressSource, /policyVersion/);
  assert.match(addressSource, /AddressAutoSettings/);
  assert.match(addressSource, /调度设置/);
  assert.match(addressSource, /:readonly="!canAuto"/);
});

test("address auto collection has one prominent page-level start and stop control", () => {
  assert.match(addressSource, /class="address-auto-master"/);
  assert.match(addressSource, /开启自动采集/);
  assert.match(addressSource, /关闭自动采集/);
  assert.match(addressSource, /aria-pressed="autoEnabled === true"/);
  assert.match(addressSource, /已保存，自动采集已开启/);
  assert.match(addressSource, /Worker 恢复后才开始采集/);
  assert.match(addressSource, /打开验证窗口/);
  assert.match(addressSource, /证据需要人工复核/);
  assert.doesNotMatch(addressSource, /class="evidence-auto-toggle"/);
});

test("only a matching operator task prompts once and preserves candidate indexes", () => {
  assert.match(addressSource, /openWaitingChallenge\(\);/);
  assert.match(addressSource, /item.ownerId === session.state.user\?\.id/);
  assert.match(addressSource, /!promptedChallenges.has\(item.key\)/);
  assert.match(addressSource, /promptedChallenges.add\(task.key\)/);
  assert.match(addressSource, /launchedBatches.has\(item.batchId\)/);
  assert.match(addressSource, /chooseStreet\(group.latest, index\)/);
  assert.match(addressSource, /默认主图 · 最高分/);
  assert.match(addressSource, /导出使用此图/);
  assert.match(addressSource, /\{ shot, index \} in streetCandidates/);
  assert.match(addressSource, /expandedStreets.has\(group.latest.id\) \? undefined : 3/);
  assert.match(addressSource, /values.filter\(value => typeof value === "string"\)/);
});

test("address review exposes live worker, active batch, row preflight and scoped controls", () => {
  assert.match(addressSource, /class="address-live-status"/);
  assert.match(addressSource, /当前批次/);
  assert.match(addressSource, /采集此档/);
  assert.match(addressSource, /preflightAddressEvidence/);
  assert.match(addressSource, /addressEvidenceActivity/);
  assert.match(addressSource, /stopAddressEvidenceControl/);
  assert.match(addressSource, /当前选中/);
  assert.match(addressSource, /当前页/);
  assert.match(addressSource, /前五页/);
  assert.match(addressSource, /全部筛选结果/);
  assert.match(addressSource, /停止控制组/);
  assert.match(addressSource, /当前无档案正在采集/);
  assert.match(addressSource, /等待网络/);
  assert.match(addressSource, /station-chip/);
});

test("compact address toolbar keeps scope previews and urgent actions accessible", () => {
  assert.match(addressSource, /const showActivity = ref\(false\)/);
  assert.match(addressSource, /@command="prepareEvidenceBatch"/);
  for (const scope of ["selected", "current_page", "first_five_pages", "all_filtered"]) {
    assert.ok(addressSource.includes('command="' + scope + '"'));
  }
  assert.match(addressSource, /command="selected" :disabled="!selectedRows.length"/);
  assert.match(addressSource, /v-if="showSummary"[\s\S]*?@click="openStopDialog">停止采集[\s\S]*?v-show="showActivity"/);
  assert.match(addressSource, /v-if="challengeWaits.length"/);
  assert.match(addressSource, /@click="prepareBatch\(false\)"/);
  assert.match(addressSource, /@click="prepareBatch\(true\)"/);
});

test("address review can clean inaccessible rows from the list", () => {
  assert.match(addressSource, /清理不可访问/);
  assert.match(addressSource, /cleanupInaccessible/);
});

test("only the assigned task receives viewer events in an uncached POST", async () => {
  const calls = [];
  const api = createBondApi(async (path, options) => {
    calls.push([path, options]);
    return new Response(JSON.stringify({ id: 1, viewer: "example" }));
  });
  const command = await api.addressChallengeCommand(5, 7, "open");
  assert.equal(JSON.parse(calls[0][1].body).viewer, true);
  await api.addressChallengeView(5, 7, command.viewer, { type: "frame" });
  const [path, options] = calls[1];
  assert.equal(path, "/api/address-evidence/session/challenges/5/7/view");
  assert.equal(options.method, "POST");
  assert.equal(options.cache, "no-store");
  assert.ok(options.headers.has("X-CSRF-Token"));
  assert.deepEqual(JSON.parse(options.body), { token: "example", event: { type: "frame" } });
});

test("address API sends scoped filters and encoded case paths", async () => {
  const calls = [];
  const api = createBondApi(async (path, options) => {
    calls.push([path, options]);
    return new Response(JSON.stringify({ items: [], total: 0, counts: {} }), { status: 200 });
  });
  await api.addressReviews({ company: "A B", state: "CA", status: "review", limit: 1000, offset: 1000 });
  assert.match(calls[0][0], /company=A\+B/);
  assert.match(calls[0][0], /state=CA/);
  assert.match(calls[0][0], /limit=1000/);
  assert.match(calls[0][0], /offset=1000/);
  await api.saveAddressReview("K/1", "different", "门牌不同");
  assert.equal(calls[1][0], "/api/address-reviews/K%2F1");
  assert.equal(calls[1][1].method, "POST");
  assert.deepEqual(JSON.parse(calls[1][1].body), { status: "different", reason: "门牌不同" });
  await api.verifyAddress("K/1", "company.principal_address", true);
  assert.equal(calls[2][0], "/api/address-reviews/K%2F1/external");
  assert.deepEqual(JSON.parse(calls[2][1].body), { address_field: "company.principal_address", force: true });
  await api.saveSmartySettings({ auth_id: "id", endpoint: "https://example.test", daily_budget: 200, concurrency: 2, interval: 0.5 });
  assert.equal(calls[3][0], "/api/smarty/settings");
  assert.equal(calls[3][1].method, "PUT");
  await api.previewSmartyBatch(["K1", "K2"]);
  assert.equal(calls[4][0], "/api/smarty/batches");
  assert.deepEqual(JSON.parse(calls[4][1].body), { case_nos: ["K1", "K2"], preview_only: true });
  await api.createSmartyBatch();
  assert.deepEqual(JSON.parse(calls[5][1].body), { case_nos: [], confirmed: true });
  await api.commandSmartyBatch(12, "pause");
  assert.equal(calls[6][0], "/api/smarty/batches/12/pause");
  await api.collectAddressEvidence("K/1");
  assert.equal(calls[7][0], "/api/address-evidence/cases/K%2F1/collect");
  assert.equal(calls[7][1].method, "POST");
  await api.retryAddressEvidence("K/1", "street_view");
  assert.equal(calls[8][0], "/api/address-evidence/cases/K%2F1/retry/street_view");
  await api.retryAddressEvidence("K/1", "subject_verification");
  assert.equal(calls[9][0], "/api/address-evidence/cases/K%2F1/retry/subject_verification");
  await api.invalidateAddressEvidence("K/1", 9, true);
  assert.equal(calls[10][0], "/api/address-evidence/cases/K%2F1/versions/9/invalid");
  await api.noteAddressEvidence("K/1", 9, "遮挡过重");
  assert.equal(calls[11][0], "/api/address-evidence/cases/K%2F1/versions/9/note");
  assert.equal(calls[11][1].method, "PATCH");
  await api.previewAddressEvidenceBatch(["K1", "K2"]);
  assert.equal(calls[12][0], "/api/address-evidence/batches");
  assert.deepEqual(JSON.parse(calls[12][1].body), { case_nos: ["K1", "K2"], preview_only: true });
  await api.commandAddressEvidenceBatch(3, "pause");
  assert.equal(calls[13][0], "/api/address-evidence/batches/3/pause");
  await api.addressEvidenceHealth();
  assert.equal(calls[14][0], "/api/address-evidence/health");
  await api.addressEvidenceSettings();
  assert.equal(calls[15][0], "/api/address-evidence/settings");
  await api.saveAddressEvidenceSettings({ max_workers: 4, smarty_limit: 2,
    opencorporates_limit: 1, maps_limit: 2, auto_daily_limit: 100, pause_on_storage: true });
  assert.equal(calls[16][1].method, "POST");
  await api.previewAddressBackfill();
  assert.equal(calls[17][0], "/api/address-evidence/backfills/preview");
  await api.createAddressBackfill(["K1", "K2"]);
  assert.deepEqual(JSON.parse(calls[18][1].body), { case_nos: ["K1", "K2"], confirmed: true });
  await api.commandAddressBackfill(3, "pause");
  assert.equal(calls[19][0], "/api/address-evidence/backfills/3/pause");
  await api.setAddressBackfillConcurrency(3, 2);
  assert.deepEqual(JSON.parse(calls[20][1].body), { max_workers: 2 });
  await api.collectAddressEvidence("K/1", true);
  assert.equal(calls[21][0], "/api/address-evidence/cases/K%2F1/collect/auto");
  assert.equal(calls[21][1].method, "POST");
  await api.preflightAddressEvidence("K/1");
  assert.equal(calls[22][0], "/api/address-evidence/cases/K%2F1/preflight");
  await api.addressEvidenceActivity();
  assert.equal(calls[23][0], "/api/address-evidence/activity");
  await api.createAddressEvidenceBatch(["K1", "K2"], {
    launchGroup: "control-123",
    scope: "current_page",
  });
  assert.equal(calls[24][0], "/api/address-evidence/batches");
  assert.deepEqual(JSON.parse(calls[24][1].body), {
    case_nos: ["K1", "K2"],
    confirmed: true,
    launch_group: "control-123",
    scope: "current_page",
  });
  await api.stopAddressEvidenceControl("control-123");
  await api.commandAddressEvidenceBatch(42, "cancel");
  assert.equal(calls[26][0], "/api/address-evidence/batches/42/cancel");
  assert.equal(calls[26][1].method, "POST");
  assert.equal(calls[25][0], "/api/address-evidence/batches/stop");
  assert.deepEqual(JSON.parse(calls[25][1].body), { launch_group: "control-123" });
});

test("address API shares the 401 session handler", async () => {
  let expired = 0;
  const api = createBondApi(async () => new Response(JSON.stringify({ detail: "expired" }), { status: 401 }),
    () => expired++);
  await assert.rejects(() => api.addressReview("K1"));
  assert.equal(expired, 1);
});

test("control preview sends the list scope and confirmation only uses its frozen token", async () => {
  const calls = [];
  const api = createBondApi(async (path, options) => {
    calls.push([path, JSON.parse(options.body)]);
    return Response.json({});
  });
  const filters = { company: "SAMPLE", state: "CA", status: "review" };
  await api.previewAddressControl("current_page", filters, [], 1000, 1000);
  await api.confirmAddressControl("control-snapshot");
  assert.deepEqual(calls, [
    ["/api/address-evidence/batches/control/preview",
      { scope: "current_page", filters, case_nos: [], offset: 1000, page_size: 1000 }],
    ["/api/address-evidence/batches/control/confirm", { token: "control-snapshot" }],
  ]);
});

test("Officers search replaces inline company and legacy detail screenshots", () => {
  assert.match(addressSource, /OpenCorporates Officers · 法人关联公司/);
  assert.match(addressSource, /group.latest\?\.document_id && showEvidenceImage\(group.latest\)/);
  assert.match(addressSource, /shots\?\.company_search === "captured"/);
  assert.match(addressSource, /未查询到匹配公司/);
  assert.match(addressSource, /继续剩余档案/);
  assert.match(addressSource, /重新采集 Officers/);
  assert.doesNotMatch(addressSource, /documentFilePath\(companyDetailGroup/);
});

test("stopping collection snapshots visible batches without changing auto enrollment", () => {
  const stop = addressSource.slice(addressSource.indexOf("function openStopDialog"), addressSource.indexOf("function candidateLocations"));
  assert.match(stop, /!canCollect.value/);
  assert.match(stop, /ids: batches.map/);
  assert.match(stop, /commandAddressEvidenceBatch\(id, "cancel"\)/);
  assert.match(stop, /await loadEvidenceActivity\(\)/);
  assert.doesNotMatch(stop, /toggleAuto|setAddressEvidenceAuto/);
});

test("address proof uses original image geometry and excludes map fallbacks", () => {
  assert.ok(addressSource.includes(".address-image img{display:block;width:100%;height:auto}"));
  assert.ok(addressSource.includes('version.metadata.panorama === true && version.metadata.fallback !== "map"'));
  assert.match(addressSource, /暂无有效街景/);
  assert.match(addressSource, /!group.latest.metadata.name_mismatch/);
});

test("evidence seconds and old zero-officer versions render accurately", () => {
  const iso = "2026-12-23T09:00:00.000Z";
  assert.equal(evidenceTime(Date.parse(iso) / 1000), iso);
  assert.equal(evidenceTime(iso), iso);
  const zero = { kind: "opencorporates_officer", metadata: { result_count: 0 }, status: "succeeded" };
  assert.equal(evidenceDisplayStatus(zero), "needs_review");
  assert.equal(evidenceDisplayStatus({ ...zero, manual: true }), "succeeded");
  assert.equal(evidenceDisplayStatus({ ...zero, kind: "opencorporates_company" }), "succeeded");
});
