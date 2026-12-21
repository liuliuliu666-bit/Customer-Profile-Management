import test from "node:test";
import assert from "node:assert/strict";
import {
  archivePath, caseStatus, createBondApi, createSession, createSessionState, menuFor,
  isAdmin, routeAccess, routeAfterLogin, caseDetailPath, caseListReturnPath,
  emptyFilters, parsePackageSummary, readArchiveList, saveArchiveList, clearArchiveList
} from "../src/bond/contract.ts";

const staff = { id: 1, username: "example_staff", display_name: "合成员工", role: "user" };
const admin = { id: 2, username: "example_admin", display_name: "合成管理员", role: "admin" };
const superadmin = { id: 3, username: "example_boss", display_name: "合成老板", role: "superadmin" };
const json = (data, status = 200) => Response.json(data, { status });
const filters = { caseNo: "  K+1 ", company: " 示例 & 公司 ", person: " 示例法人 ",
  owner: " 员工 ", type: "client", hasErrors: true };

test("same-origin Cookie options and exact auth endpoints", async () => {
  const paths = [];
  const api = createBondApi(async (path, opts) => {
    paths.push([path, opts]);
    return json(path.endsWith("logout") ? { ok: true } : { user: staff });
  });
  assert.equal((await api.me()).user.id, 1);
  await api.login("example_staff", "Synthetic-password");
  await api.logout();
  assert.deepEqual(paths.map(([path]) => path), ["/api/auth/me", "/api/auth/login", "/api/auth/logout"]);
  assert.ok(paths.every(([, opts]) => opts.credentials === "same-origin"));
  assert.equal(paths[1][1].method, "POST");
  assert.equal(paths[2][1].method, "POST");
  assert.deepEqual(JSON.parse(paths[1][1].body), { username: "example_staff", password: "Synthetic-password" });
});

test("source file rename and pending classification use scoped case endpoints", async () => {
  const calls = [];
  const api = createBondApi(async (path, options) => {
    calls.push([path, options.method, JSON.parse(options.body)]);
    return json({ case: { case_no: "K+1" }, documents: [] });
  });
  await api.renameCaseFile("K+1", "document", 9, "人工文件.pdf");
  await api.renameCaseFile("K+1", "sheet", 2, "街景.png");
  await api.setCaseMaterialType("K+1", 9, "statement");
  assert.deepEqual(calls, [
    ["/api/cases/K%2B1/documents/9/name", "PATCH", { name: "人工文件.pdf" }],
    ["/api/cases/K%2B1/sheet-images/2/name", "PATCH", { name: "街景.png" }],
    ["/api/cases/K%2B1/documents/9/type", "PATCH", { kind: "statement" }]
  ]);
});

test("stale CSRF response refreshes the token and retries a write once", async () => {
  let calls = 0;
  const tokens = [];
  const api = createBondApi(async (_path, options) => {
    calls += 1;
    tokens.push(options.headers.get("X-CSRF-Token"));
    return calls === 1 ? json({ detail: "CSRF 校验失败" }, 403) : json({ ok: true });
  });
  assert.deepEqual(await api.logout(), { ok: true });
  assert.equal(calls, 2);
  assert.ok(tokens.every(Boolean));
});

test("filters and pagination match the backend and owner is admin only", () => {
  const params = new URL(archivePath(filters, 3, 20, true), "http://127.0.0.1").searchParams;
  assert.deepEqual(Object.fromEntries(params), { q: "", limit: "20", offset: "40", has_errors: "1",
    person: "示例法人", owner: "员工", case_type: "client", case_no: "K+1", company: "示例 & 公司" });
  assert.equal(new URL(archivePath(filters, 1, 100, false), "http://127.0.0.1").searchParams.get("owner"), "");
  const extended = new URL(archivePath({ ...filters, state: "ca", status: "needs_review", completeness: "missing_company" },
    1, 20, true), "http://127.0.0.1").searchParams;
  assert.equal(extended.get("company_state"), "CA");
  assert.equal(extended.get("status"), "needs_review");
  assert.equal(extended.get("completeness"), "missing_company");
  const trash = new URL(archivePath({ ...filters, deleted: true }, 1, 20, true), "http://127.0.0.1").searchParams;
  assert.equal(trash.get("deleted"), "1");
  assert.equal(new URL(archivePath({ ...filters, deleted: false }, 1, 20, true), "http://127.0.0.1").searchParams.get("deleted"), null);
  assert.equal(new URL(archivePath({ ...filters, batchId: "7" }, 1, 20, true), "http://127.0.0.1").searchParams.get("batch_id"), "7");
});

test("batch export posts case numbers and decode summary from the response header", async () => {
  const calls = [];
  const api = createBondApi(async (path, options) => {
    calls.push([path, options.method, JSON.parse(options.body)]);
    return new Response("zip-bytes", { status: 200,
      headers: { "Content-Type": "application/zip",
        "X-Package-Summary": btoa(String.fromCharCode(...new TextEncoder().encode(JSON.stringify(
          { counts: { total: 1, exported: 1, skipped: 0, failed: 0 },
            cases: [{ case_no: "2026120501", status: "exported", folder: "2026120501EXAMPLE LLC",
                      reason_code: "", reason: "" }] })))) } });
  });
  const response = await api.casePackageBatch(["2026120501"]);
  assert.equal(await response.text(), "zip-bytes");
  assert.deepEqual(calls, [["/api/cases/package-batch", "POST", { case_nos: ["2026120501"] }]]);
  assert.deepEqual(parsePackageSummary(response.headers.get("X-Package-Summary")), {
    counts: { total: 1, exported: 1, skipped: 0, failed: 0 },
    cases: [{ case_no: "2026120501", status: "exported", folder: "2026120501EXAMPLE LLC", reason_code: "", reason: "" }]
  });
  assert.equal(parsePackageSummary(null), null);
  assert.equal(parsePackageSummary("not-base64!!"), null);
  const deletes = [];
  const deleteApi = createBondApi(async (path, options) => {
    deletes.push([path, options.method, JSON.parse(options.body)]);
    return json({ deleted: ["2026120501"], skipped: [], denied: [] });
  });
  assert.deepEqual((await deleteApi.deleteCases(["2026120501"])).deleted, ["2026120501"]);
  assert.deepEqual(deletes, [["/api/cases/delete-batch", "POST", { case_nos: ["2026120501"], confirm: true }]]);
  const restores = [];
  const restoreApi = createBondApi(async (path, options) => {
    restores.push([path, options.method]);
    return json({ case: { case_no: "K+1" }, fields: [], documents: [], validations: [] });
  });
  await restoreApi.restoreCase("K+1");
  assert.deepEqual(restores, [["/api/cases/K%2B1/restore", "POST"]]);
});

test("session resume coalesces requests and the backend result determines role", async () => {
  let count = 0;
  const state = createSessionState();
  const session = createSession({ me: async () => { count++; return { user: admin }; } }, state);
  await Promise.all([session.resume(), session.resume()]);
  assert.equal(count, 1);
  assert.equal(state.user, admin);
  assert.ok(isAdmin(state.user));
  assert.deepEqual(menuFor(staff).map(item => item.path), ["/batches", "/", "/new", "/address-reviews"]);
  assert.deepEqual(menuFor(admin).map(item => item.path),
    ["/batches", "/", "/new", "/address-reviews", "/admin/owners", "/accounts", "/roles", "/audit"]);
  assert.equal(menuFor(superadmin).some(item => item.path === "/dashboard"), true);
  assert.deepEqual(menuFor(null), []);
  assert.equal(routeAfterLogin("/admin/owners", staff), "/");
  assert.equal(routeAfterLogin("/admin/owners", admin), "/admin/owners");
  assert.equal(routeAfterLogin("/dashboard", admin), "/");
  assert.equal(routeAfterLogin("/dashboard", superadmin), "/dashboard");
  assert.equal(routeAfterLogin("//example.invalid", admin), "/");
});

test("401 expires a live session but a delayed response cannot expire a newer one", async () => {
  let expirationCount = 0;
  let finish;
  const state = createSessionState();
  const api = createBondApi(async path => path.startsWith("/api/cases") ?
    new Promise(resolve => { finish = resolve; }) : json({ user: admin }), () => {
      expirationCount++;
      session.clear();
    }, () => state.epoch);
  const session = createSession(api, state);
  await session.login("example_admin", "Synthetic-password");
  const old = assert.rejects(api.listCases(filters, 1, 20, true), { status: 401 });
  await session.login("example_admin", "Synthetic-password");
  finish(json({ detail: "登录已失效" }, 401));
  await old;
  assert.equal(expirationCount, 0);
  const current = assert.rejects(api.listCases(filters, 1, 20, true), { status: 401 });
  finish(json({ detail: "登录已失效" }, 401));
  await current;
  assert.equal(expirationCount, 1);
  assert.equal(state.user, null);
});

test("unavailable session lookup is distinguishable from 401, logout clears local data", async () => {
  const state = createSessionState();
  let fail = true;
  const api = createBondApi(async path => {
    if (path.endsWith("logout")) return json({ detail: "测试服务不可用" }, 503);
    return fail ? json({}, 503) : json({ detail: "请先登录" }, 401);
  });
  const session = createSession(api, state);
  await session.resume();
  assert.equal(state.phase, "unavailable");
  fail = false;
  await session.resume(true);
  assert.equal(state.phase, "ready");
  state.user = staff;
  await assert.rejects(session.logout(), { status: 503 });
  assert.equal(state.user, null);
});

test("archive states match existing labels", () => {
  assert.deepEqual(["draft", "recognized", "needs_review", "archived"].map(value => caseStatus(value).label),
    ["草稿", "已识别", "待复核", "已入档"]);
});

test("route guards send anonymous users to login and deny the admin entry to staff", () => {
  assert.deepEqual(routeAccess("/", {}, null, null), { name: "login", query: { next: "/" } });
  assert.equal(routeAccess("/login", { public: true }, null, null), true);
  assert.equal(routeAccess("/login", { public: true }, "/admin/owners", admin), "/admin/owners");
  assert.deepEqual(routeAccess("/admin/owners", { admin: true }, null, staff), { name: "forbidden" });
  assert.equal(routeAccess("/admin/owners", { admin: true }, null, admin), true);
  assert.deepEqual(routeAccess("/dashboard", { permission: "dashboard.view" }, null, admin), { name: "forbidden" });
  assert.equal(routeAccess("/dashboard", { permission: "dashboard.view" }, null, superadmin), true);
  assert.deepEqual(routeAccess("/dashboard", { permission: "dashboard.view", superadmin: true }, null,
    { ...admin, permissions: [...(admin.permissions ?? []), "dashboard.view"] }), { name: "forbidden" });
});

test("details use an encoded read-only API path and can resume after login", async () => {
  const calls = [];
  const api = createBondApi(async (path, options) => {
    calls.push([path, options.method]);
    return json({ case: { case_no: "K+1" }, fields: [], documents: [], validations: [] });
  });
  assert.equal((await api.caseDetail("K+1")).case.case_no, "K+1");
  assert.deepEqual(calls, [["/api/cases/K%2B1", undefined]]);
  assert.equal(caseDetailPath("K+1", true), "/cases/K%2B1?from=owners");
  assert.equal(caseDetailPath("K+1", false, "7"), "/cases/K%2B1?from=batch&batch_id=7");
  assert.equal(caseListReturnPath("owners", admin), "/admin/owners");
  assert.equal(caseListReturnPath("owners", staff), "/");
  assert.equal(caseListReturnPath("batch", staff, "7"), "/batches/7");
  assert.equal(caseListReturnPath("batch", staff, "ungrouped"), "/batches/ungrouped");
  assert.equal(caseListReturnPath("batch", staff, "bad/path"), "/");
  assert.equal(routeAfterLogin("/cases/K%2B1?from=owners", staff), "/cases/K%2B1");
  assert.equal(routeAfterLogin("/cases/K%2B1?from=batch&batch_id=7", staff), "/cases/K%2B1?from=batch&batch_id=7");
  assert.equal(routeAfterLogin("/cases/K%2B1?from=batch&batch_id=7&append=1", staff),
    "/cases/K%2B1?from=batch&batch_id=7&append=1");
  assert.equal(routeAfterLogin("/batches/7", staff), "/batches/7");
  assert.equal(routeAfterLogin("/batches/ungrouped", staff), "/batches/ungrouped");
  assert.equal(routeAfterLogin("/batches/day/2026-12-17", staff), "/batches/day/2026-12-17");
});

test("case batch list supports a Beijing date child-batch filter", async () => {
  const calls = [];
  const api = createBondApi(async path => {
    calls.push(path);
    return json({ items: [], days: [], ungrouped: {} });
  });
  await api.listCaseBatches("2026-12-17");
  await api.listCaseBatches();
  assert.deepEqual(calls, ["/api/case-batches?day=2026-12-17", "/api/case-batches"]);
});

test("archive names are renamed with scoped PATCH requests", async () => {
  const calls = [];
  const api = createBondApi(async (path, options) => {
    calls.push([path, options.method, options.headers.get("Content-Type"), options.headers.get("X-CSRF-Token"),
      JSON.parse(options.body)]);
    return json({ batch: {}, archive: {} });
  });
  await api.renameCaseBatch(7, "客户自定义批次");
  await api.renameCaseBatchDay("2026-12-17", "客户自定义大档案");
  assert.deepEqual(calls, [
    ["/api/case-batches/7", "PATCH", "application/json", "node-test-csrf", { name: "客户自定义批次" }],
    ["/api/case-batches/day/2026-12-17", "PATCH", "application/json", "node-test-csrf", { name: "客户自定义大档案" }]
  ]);
});

test("sub-archive deletion posts to the scoped delete endpoint", async () => {
  const calls = [];
  const api = createBondApi(async (path, options) => {
    calls.push([path, options.method, options.headers.get("X-CSRF-Token")]);
    return json({ deleted: true, batch_id: 7, deleted_cases: ["2026121701"], skipped: [], denied: [] });
  });
  const result = await api.deleteCaseBatch(7);
  assert.equal(result.deleted, true);
  assert.deepEqual(result.deleted_cases, ["2026121701"]);
  assert.deepEqual(calls, [["/api/case-batches/7/delete", "POST", "node-test-csrf"]]);
});

test("progress sheet sends the explicitly selected child batches", async () => {
  const calls = [];
  const api = createBondApi(async (path, options) => {
    calls.push([path, JSON.parse(options.body)]);
    return new Response(new Uint8Array([1]), { status: 200, headers: { "Content-Type": "application/octet-stream" } });
  });
  await api.progressSheet({ start: "2026-12-17", end: "", batchIds: ["2", "ungrouped"] });
  assert.deepEqual(calls, [["/api/cases/progress-sheet",
    { start: "2026-12-17", end: "", batch_ids: ["2", "ungrouped"] }]]);
});

test("archive list snapshot preserves drafts, filters and pagination only for the same account", () => {
  const values = new Map();
  const storage = {
    setItem: (key, value) => values.set(key, value),
    getItem: key => values.get(key) ?? null,
    removeItem: key => values.delete(key)
  };
  const applied = { ...emptyFilters(), caseNo: "K90", owner: "合成员工", type: "client", hasErrors: true };
  const snapshot = { form: { ...applied, company: "DRAFT ONLY" }, applied, page: 3, pageSize: 10 };
  saveArchiveList(admin, snapshot, storage);
  assert.deepEqual(readArchiveList(admin, storage), snapshot);
  assert.equal(readArchiveList(staff, storage), null);
  assert.equal(readArchiveList({ ...admin, role: "user" }, storage), null);
  clearArchiveList(storage);
  assert.equal(readArchiveList(admin, storage), null);
});
