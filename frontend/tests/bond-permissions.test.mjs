import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { can, createBondApi, menuFor, routeAccess } from "../src/bond/contract.ts";

const user = { id: 1, username: "user", role: "user" };
const admin = { id: 2, username: "admin", role: "admin" };
const boss = { id: 3, username: "boss", role: "superadmin" };

test("navigation and route guards follow server permissions, not role names alone", () => {
  const limited = { ...user, permissions: ["address.view"] };
  assert.deepEqual(menuFor(limited).map(item => item.path), ["/batches", "/", "/address-reviews"]);
  assert.equal(can(limited, "case.create"), false);
  assert.deepEqual(routeAccess("/new", { permission: "case.create" }, null, limited), { name: "forbidden" });
  assert.equal(routeAccess("/", { permission: "address.view" }, null, limited), true);
  assert.equal(menuFor(admin).some(item => item.path === "/accounts"), true);
  assert.equal(menuFor(admin).some(item => item.path === "/dashboard"), false);
  assert.equal(menuFor({ ...admin, permissions: [...(admin.permissions ?? []), "dashboard.view"] })
    .some(item => item.path === "/dashboard"), false);
  assert.equal(menuFor(boss).some(item => item.path === "/dashboard"), true);
});

test("account writes send the CSRF header and stable API paths", async () => {
  const calls = [];
  const api = createBondApi(async (path, options) => {
    calls.push([path, options]);
    return Response.json({ id: 9, username: "target", role: "user", permissions: [] });
  });
  await api.register({ invite_code: "invite", username: "new", display_name: "New", password: "password123" });
  await api.approveAccount(9);
  await api.changeAccountRole(9, "user");
  await api.setAccountPermissions(9, { "audit.view": true });
  assert.deepEqual(calls.map(([path]) => path), [
    "/api/auth/register", "/api/accounts/9/approve", "/api/accounts/9/role", "/api/accounts/9/permissions"
  ]);
  assert.ok(calls.every(([, options]) => options.headers.get("X-CSRF-Token") === "node-test-csrf"));
});

test("role policy API publishes versions and page is superadmin-writable", async () => {
  const calls = [];
  const api = createBondApi(async (path, options) => {
    calls.push([path, options]);
    return Response.json({ id: 2, version: 2, entries: [] });
  });
  await api.rolePolicies();
  await api.rolePolicyVersion(1);
  await api.publishRolePolicies([{ state: "California", company_type: "LLC",
    responsible_roles: ["member"], review_roles: [], ignored_roles: [],
    inactive_action: "review", terminal_action: "block", active: true }]);
  assert.deepEqual(calls.map(([path]) => path), [
    "/api/role-policies", "/api/role-policies/versions/1", "/api/role-policies/publish"
  ]);
  assert.equal(calls[2][1].method, "POST");
  assert.equal(calls[2][1].headers.get("X-CSRF-Token"), "node-test-csrf");
  const source = await readFile(new URL("../src/bond/RolePermissions.vue", import.meta.url), "utf8");
  assert.match(source, /canEdit = computed\(\(\) => session\.state\.user\?\.role === "superadmin"\)/);
  assert.match(source, /发布新版本/);
  assert.match(source, /受影响州/);
  assert.match(source, /openVersion/);
});

test("registration and dashboard routes are present and dashboard refreshes every 30 seconds", async () => {
  const router = await readFile(new URL("../src/bond/router.ts", import.meta.url), "utf8");
  const dashboard = await readFile(new URL("../src/bond/OwnerDashboard.vue", import.meta.url), "utf8");
  assert.match(router, /path: "\/register"/);
  assert.match(router, /path: "dashboard"/);
  assert.match(router, /permission: "dashboard\.view"/);
  assert.match(router, /superadmin: true/);
  assert.match(dashboard, /30_000/);
  assert.match(dashboard, /owner-skeleton/);
  assert.match(dashboard, /v-if="!data"/);
});

test("archive list exposes a daily batch selector and keeps batch labels visible", async () => {
  const archiveList = await readFile(new URL("../src/bond/ArchiveList.vue", import.meta.url), "utf8");
  assert.match(archiveList, /日期批次/);
  assert.match(archiveList, /全部日期批次/);
  assert.match(archiveList, /历史未分组档案/);
  assert.match(archiveList, /applyBatchFilter/);
  assert.match(archiveList, /row\.batch_name/);
  assert.match(archiveList, /caseBatchTypeLabel/);
});

test("local recognition loads generic GLM vision configuration", async () => {
  const source = await readFile(new URL("../../scripts/local-recognition.mjs", import.meta.url), "utf8");
  assert.match(source, /\.local\/glm\.env/);
  assert.match(source, /BOND_VISION_VERIFY_FIELDS/);
  assert.match(source, /BOND_LOCAL_AGENT_ENABLED/);
  assert.match(source, /BOND_LOCAL_AGENT_TIMEOUT/);
});

test("daily archives and date batches expose custom name forms and rename controls", async () => {
  const contract = await readFile(new URL("../src/bond/contract.ts", import.meta.url), "utf8");
  const dayList = await readFile(new URL("../src/bond/CaseBatchDayList.vue", import.meta.url), "utf8");
  const batchList = await readFile(new URL("../src/bond/CaseBatchList.vue", import.meta.url), "utf8");
  const singleForm = await readFile(new URL("../src/bond/CaseMaterialForm.vue", import.meta.url), "utf8");
  const batchForm = await readFile(new URL("../src/bond/BatchUpload.vue", import.meta.url), "utf8");
  assert.match(contract, /renameCaseBatch:/);
  assert.match(contract, /renameCaseBatchDay:/);
  assert.match(contract, /caseBatchTypeLabel/);
  assert.match(dayList, /api\.renameCaseBatchDay/);
  assert.match(dayList, /自定义大档案名称/);
  assert.match(batchList, /api\.renameCaseBatch\(/);
  assert.match(batchList, /api\.renameCaseBatchDay/);
  assert.match(batchList, /自定义日期批次名称/);
  assert.match(batchList, /caseBatchTypeLabel/);
  assert.match(batchList, /row\.case_type/);
  assert.match(batchList, /canDelete/);
  assert.match(batchList, /api\.deleteCaseBatch/);
  assert.match(batchList, /确认删除/);
  assert.match(batchList, /移入回收站/);
  assert.match(singleForm, /首次日期大档案名称/);
  assert.match(singleForm, /首次日期批次名称/);
  assert.match(singleForm, /客户公司与自有公司分别归入不同子档案/);
  assert.match(batchForm, /首次日期大档案名称/);
  assert.match(batchForm, /首次日期批次名称/);
  assert.match(batchForm, /客户公司和自有公司会进入当天大档案下的不同子档案/);
});

test("archive list wires drag selection, blue marquee and row highlight", async () => {
  const archiveList = await readFile(new URL("../src/bond/ArchiveList.vue", import.meta.url), "utf8");
  assert.match(archiveList, /document\.addEventListener\("pointerdown", onTablePointerDown\)/);
  assert.match(archiveList, /isBlockedDragRegion/);
  assert.match(archiveList, /batch-drag-box/);
  assert.match(archiveList, /batch-row-selected/);
  assert.match(archiveList, /toggleRowSelection/);
  assert.match(archiveList, /requestAnimationFrame/);
});

test("progress export requires explicitly selected daily batches", async () => {
  const archiveList = await readFile(new URL("../src/bond/ArchiveList.vue", import.meta.url), "utf8");
  assert.match(archiveList, /日期批次（可多选）/);
  assert.match(archiveList, /请至少选择一个日期批次/);
  assert.match(archiveList, /progressBatchIds/);
  assert.match(archiveList, /batchIds: \[\.\.\.progressBatchIds\.value\]/);
});
