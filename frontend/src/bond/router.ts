import { createRouter, createWebHistory } from "vue-router";
import { routeAccess } from "./contract";
import { onSessionExpired, session } from "./session";
import BondLayout from "../layout/index.vue";
import ArchiveList from "./ArchiveList.vue";
import CaseBatchList from "./CaseBatchList.vue";
import CaseBatchDayList from "./CaseBatchDayList.vue";
import CaseDetail from "./CaseDetail.vue";
import NewCase from "./NewCase.vue";
import LoginPage from "./LoginPage.vue";
import RegisterPage from "./RegisterPage.vue";
import PendingPage from "./PendingPage.vue";
import ForbiddenPage from "./ForbiddenPage.vue";
import { localRecognition } from "./recognition-mode";

const sortingAvailable = localRecognition || import.meta.env.VITE_BOND_DEMO === "1";

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/login", name: "login", component: LoginPage, meta: { public: true } },
    { path: "/register", name: "register", component: RegisterPage, meta: { public: true } },
    { path: "/pending", name: "pending", component: PendingPage, meta: { public: true } },
    {
      path: "/", component: BondLayout, children: [
        { path: "batches", name: "case-batches", component: CaseBatchDayList, meta: { permission: "address.view" } },
        { path: "batches/day/:day", name: "batch-day", component: CaseBatchList, meta: { permission: "address.view" } },
        { path: "batches/:batchId", name: "batch-archives", component: ArchiveList, meta: { permission: "address.view" } },
        { path: "", name: "archives", component: ArchiveList, meta: { permission: "address.view" } },
        { path: "new", name: "new-case", component: NewCase, props: { mode: "single" }, meta: { permission: "case.create" } },
        { path: "batch-upload", name: "batch-upload", component: NewCase, props: { mode: "batch" }, meta: { permission: "case.create" } },
        ...(sortingAvailable ? [{ path: "sorting", name: "sorting", component: () => import("./MaterialSorting.vue"),
          meta: { permission: "address.view" } }] : []),
        { path: "address-reviews", name: "address-reviews", component: () => import("./AddressReview.vue"),
          meta: { permission: "address.view" } },
        { path: "cases/:caseNo", name: "case-detail", component: CaseDetail, props: true },
        { path: "admin/owners", name: "owners", component: ArchiveList, meta: { permission: "case.view_all" } },
        { path: "dashboard", name: "dashboard", component: () => import("./OwnerDashboard.vue"),
          meta: { permission: "dashboard.view", superadmin: true } },
        { path: "accounts", name: "accounts", component: () => import("./AccountManagement.vue"),
          meta: { permission: "user.manage" } },
        { path: "roles", name: "roles", component: () => import("./RolePermissions.vue"),
          meta: { permission: "user.manage" } },
        { path: "audit", name: "audit", component: () => import("./AuditLog.vue"),
          meta: { permission: "audit.view" } },
        { path: "403", name: "forbidden", component: ForbiddenPage }
      ]
    },
    { path: "/:catchAll(.*)*", redirect: "/" }
  ]
});

router.beforeEach(async to => {
  const user = await session.resume();
  return routeAccess(to.fullPath, to.meta, to.query.next, user);
});

onSessionExpired(() => {
  const route = router.currentRoute.value;
  if (route.name !== "login") void router.replace({ name: "login", query: { next: route.fullPath, expired: "1" } });
});

export default router;
