<script setup lang="ts">
// 固定账号权限矩阵与可版本发布的主体角色策略。管理员只读，超级管理员可发布新版本。
import { computed, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessageBox } from "element-plus";
import type { PermissionMatrix, RolePolicyEntry, RolePolicySnapshot } from "./contract";
import { api, session } from "./session";

const route = useRoute();
const router = useRouter();
const matrix = ref<PermissionMatrix | null>(null);
const policy = ref<RolePolicySnapshot | null>(null);
const viewedVersion = ref<RolePolicySnapshot | null>(null);
const error = ref("");
const busy = ref(false);
const editorOpen = ref(false);
const form = ref<RolePolicyEntry>(emptyEntry());
const affectedStates = ref(new Set<string>());
const canEdit = computed(() => session.state.user?.role === "superadmin");
const shownPolicy = computed(() => viewedVersion.value || policy.value);
const shownEntries = computed(() => [...(shownPolicy.value?.entries || [])].sort((left, right) =>
  `${left.state}/${left.company_type}`.localeCompare(`${right.state}/${right.company_type}`)));
const roleClasses = computed(() => shownPolicy.value?.role_classes ||
  ["director", "officer", "president", "ceo", "managing_member", "manager", "member",
    "partner", "managing_partner", "legal_representative", "authorized_person",
    "shareholder", "unknown"]);
const groupLabel: Record<string, string> = {
  address: "地址与证据", case: "档案", config: "配置", account: "账号与审计", dashboard: "仪表盘"
};
const roleLabel: Record<string, string> = {
  director: "Director", officer: "Officer", president: "President", ceo: "CEO",
  managing_member: "Managing Member", manager: "Manager", member: "普通 Member",
  partner: "Partner", managing_partner: "Managing Partner",
  legal_representative: "Legal Representative", authorized_person: "Authorized Person",
  shareholder: "Shareholder", unknown: "未知角色"
};
const actionLabel: Record<string, string> = {
  review: "人工待审", supplement: "补件", block: "阻断"
};
const defaultEntry = computed(() => policy.value?.entries.find(entry =>
  entry.state === "*" && entry.company_type === "*" && entry.active));

function emptyEntry(): RolePolicyEntry {
  return {
    id: -Date.now(), state: "", company_type: "*", responsible_roles: [],
    review_roles: [], ignored_roles: [], inactive_action: "review",
    terminal_action: "block", active: true
  };
}

async function load() {
  error.value = "";
  try {
    const [permissionMatrix, currentPolicy] = await Promise.all([api.roles(), api.rolePolicies()]);
    matrix.value = permissionMatrix;
    policy.value = currentPolicy;
    const version = Number(route.query.policyVersion || 0);
    viewedVersion.value = version && version !== currentPolicy.id
      ? await api.rolePolicyVersion(version) : null;
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "读取角色策略失败";
  }
}

function openCreate() {
  form.value = emptyEntry();
  editorOpen.value = true;
}

function openEdit(entry: RolePolicyEntry) {
  form.value = { ...entry, responsible_roles: [...entry.responsible_roles],
    review_roles: [...entry.review_roles], ignored_roles: [...entry.ignored_roles] };
  editorOpen.value = true;
}

function saveEntry() {
  if (!form.value.state.trim()) {
    error.value = "注册州不能为空";
    return;
  }
  const overlap = form.value.responsible_roles.some(role =>
    form.value.review_roles.includes(role) || form.value.ignored_roles.includes(role)) ||
    form.value.review_roles.some(role => form.value.ignored_roles.includes(role));
  if (overlap) {
    error.value = "负责人、待审和忽略角色不能重叠";
    return;
  }
  const duplicate = (policy.value?.entries || []).some(entry => entry.id !== form.value.id &&
    entry.state.trim().toLowerCase() === form.value.state.trim().toLowerCase() &&
    entry.company_type === form.value.company_type);
  if (duplicate) {
    error.value = "同一注册州和公司类型只能保留一条策略";
    return;
  }
  const entries = [...(policy.value?.entries || [])];
  const index = entries.findIndex(entry => entry.id === form.value.id);
  const saved = { ...form.value, state: form.value.state.trim(), id: form.value.id || -Date.now() };
  if (index >= 0) entries[index] = saved;
  else entries.push(saved);
  policy.value = { ...policy.value!, entries };
  affectedStates.value.add(saved.state);
  editorOpen.value = false;
  error.value = "";
}

function toggleEntry(entry: RolePolicyEntry) {
  const entries = (policy.value?.entries || []).map(item =>
    item.id === entry.id ? { ...item, active: !item.active } : item);
  policy.value = { ...policy.value!, entries };
  affectedStates.value.add(entry.state);
}

async function publish() {
  if (!policy.value || !canEdit.value) return;
  const affected = [...affectedStates.value].sort();
  const summary = affected.length ? affected.join("、") : "无本地修改";
  try {
    await ElMessageBox.confirm(
      `受影响州：${summary}\n通用默认角色：${(defaultEntry.value?.responsible_roles || []).map(
        role => roleLabel[role] || role).join("、") || "无"}\n发布后仅新任务使用新版本。`,
      "发布主体角色策略",
      { confirmButtonText: "发布新版本", cancelButtonText: "返回检查", type: "warning" }
    );
  } catch {
    return;
  }
  busy.value = true;
  try {
    const entries = policy.value.entries.map(({ id: _id, ...entry }) => entry);
    policy.value = await api.publishRolePolicies(entries);
    affectedStates.value.clear();
    viewedVersion.value = null;
    await router.replace({ name: "roles" });
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "发布策略失败";
  } finally {
    busy.value = false;
  }
}

async function openVersion(id: number) {
  try {
    viewedVersion.value = await api.rolePolicyVersion(id);
    await router.replace({ name: "roles", query: { policyVersion: String(id) } });
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "读取历史版本失败";
  }
}

onMounted(load);
</script>

<template>
  <section class="bond-page">
    <header class="bond-page-heading">
      <div>
        <p class="bond-kicker">固定三级角色</p>
        <h1>角色权限</h1>
        <p class="subtle">账号权限矩阵不可删除；主体角色策略按州和公司类型发布不可变版本。</p>
      </div>
      <el-button v-if="canEdit && !viewedVersion" type="primary" @click="openCreate">新增策略</el-button>
    </header>
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    <el-alert v-if="!canEdit" title="管理员只读；只有超级管理员可以发布主体角色策略。" type="info"
      :closable="false" show-icon />

    <section class="policy-panel">
      <header>
        <div>
          <h2>主体角色策略</h2>
          <p v-if="shownPolicy">
            v{{ shownPolicy.version }} · 生效 {{ shownPolicy.effective_at }}
            <span v-if="viewedVersion" class="history-mark">历史版本</span>
          </p>
        </div>
        <div v-if="canEdit && !viewedVersion" class="policy-actions">
          <span>{{ affectedStates.size }} 个州待发布</span>
          <el-button :loading="busy" type="primary" @click="publish">发布新版本</el-button>
        </div>
        <el-button v-else-if="viewedVersion" @click="router.replace({ name: 'roles' })">返回当前版本</el-button>
      </header>

      <el-table :data="shownEntries" row-key="id" class="policy-table">
        <el-table-column prop="state" label="注册州" min-width="120" />
        <el-table-column prop="company_type" label="公司类型" width="120" />
        <el-table-column label="负责人角色" min-width="240">
          <template #default="{ row }">
            <el-tag v-for="role in row.responsible_roles" :key="role" type="success" effect="plain">
              {{ roleLabel[role] || role }}
            </el-tag>
            <span v-if="!row.responsible_roles.length" class="subtle">无</span>
          </template>
        </el-table-column>
        <el-table-column label="待审角色" min-width="220">
          <template #default="{ row }">
            <el-tag v-for="role in row.review_roles" :key="role" type="warning" effect="plain">
              {{ roleLabel[role] || role }}
            </el-tag>
            <span v-if="!row.review_roles.length" class="subtle">无</span>
          </template>
        </el-table-column>
        <el-table-column label="忽略角色" min-width="180">
          <template #default="{ row }">
            <el-tag v-for="role in row.ignored_roles" :key="role" type="info" effect="plain">
              {{ roleLabel[role] || role }}
            </el-tag>
            <span v-if="!row.ignored_roles.length" class="subtle">无</span>
          </template>
        </el-table-column>
        <el-table-column label="Inactive" width="100">
          <template #default="{ row }">{{ actionLabel[row.inactive_action] }}</template>
        </el-table-column>
        <el-table-column label="终态" width="90">
          <template #default="{ row }">{{ actionLabel[row.terminal_action] }}</template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="row.active ? 'success' : 'info'">{{ row.active ? "启用" : "停用" }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column v-if="canEdit && !viewedVersion" label="操作" width="150" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openEdit(row)">修改</el-button>
            <el-button link :type="row.active ? 'warning' : 'success'" @click="toggleEntry(row)">
              {{ row.active ? "停用" : "启用" }}
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <div class="policy-history">
        <strong>已发布版本</strong>
        <el-button v-for="item in policy?.versions || []" :key="item.id" link
          :type="shownPolicy?.id === item.id ? 'primary' : 'default'" @click="openVersion(item.id)">
          v{{ item.version }} · {{ item.entry_count }} 条
        </el-button>
      </div>
    </section>

    <section class="permission-panel">
      <h2>账号默认权限矩阵</h2>
      <div class="permission-matrix">
        <div class="permission-matrix-head">
          <strong>权限键</strong>
          <span v-for="role in matrix?.roles" :key="role.key">{{ role.label }}</span>
        </div>
        <section v-for="group in matrix?.groups" :key="group.group">
          <h3>{{ groupLabel[group.group] || group.group }}</h3>
          <div v-for="item in group.items" :key="item.key" class="permission-matrix-row">
            <span><code>{{ item.key }}</code><small>{{ item.label }}</small></span>
            <span v-for="role in matrix?.roles" :key="role.key"
              :class="item.default[role.key] ? 'permission-yes' : 'permission-no'">
              {{ item.default[role.key] ? "允许" : "—" }}
            </span>
          </div>
        </section>
      </div>
    </section>

    <el-dialog v-model="editorOpen" :title="form.id > 0 ? '修改角色策略' : '新增角色策略'"
      width="min(680px, 94vw)">
      <el-form label-position="top">
        <div class="policy-form-grid">
          <el-form-item label="注册州">
            <el-input v-model="form.state" placeholder="明确州名；* 表示全州通用" />
          </el-form-item>
          <el-form-item label="公司类型">
            <el-select v-model="form.company_type">
              <el-option v-for="kind in policy?.company_types || []" :key="kind" :label="kind" :value="kind" />
            </el-select>
          </el-form-item>
        </div>
        <el-form-item label="负责人角色">
          <el-select v-model="form.responsible_roles" multiple>
            <el-option v-for="role in roleClasses.filter(item => item !== 'unknown')"
              :key="role" :label="roleLabel[role] || role" :value="role" />
          </el-select>
        </el-form-item>
        <el-form-item label="待审角色">
          <el-select v-model="form.review_roles" multiple>
            <el-option v-for="role in roleClasses.filter(item => item !== 'unknown')"
              :key="role" :label="roleLabel[role] || role" :value="role" />
          </el-select>
        </el-form-item>
        <el-form-item label="忽略角色">
          <el-select v-model="form.ignored_roles" multiple>
            <el-option v-for="role in roleClasses.filter(item => item !== 'unknown')"
              :key="role" :label="roleLabel[role] || role" :value="role" />
          </el-select>
        </el-form-item>
        <div class="policy-form-grid">
          <el-form-item label="Inactive 动作">
            <el-select v-model="form.inactive_action">
              <el-option label="人工待审" value="review" />
              <el-option label="补件" value="supplement" />
            </el-select>
          </el-form-item>
          <el-form-item label="终态动作">
            <el-input model-value="阻断" disabled />
          </el-form-item>
        </div>
      </el-form>
      <template #footer>
        <el-button @click="editorOpen = false">取消</el-button>
        <el-button type="primary" @click="saveEntry">保存到待发布版本</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.policy-panel,.permission-panel{display:grid;gap:14px;padding:16px;border:1px solid #d9e0e8;border-radius:8px;background:#f8fafc}
.policy-panel>header{display:flex;justify-content:space-between;gap:16px;align-items:flex-start}
.policy-panel h2,.permission-panel h2,.permission-panel h3{margin:0}
.policy-panel p{margin:4px 0;color:#64748b}
.policy-actions{display:flex;align-items:center;gap:12px;color:#8a5b00;font-size:13px}
.policy-table{width:100%}.policy-table .el-tag{margin:2px 4px 2px 0}
.history-mark{margin-left:8px;color:#b45309;font-weight:600}
.policy-history{display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding-top:10px;border-top:1px solid #e2e8f0}
.policy-history strong{margin-right:8px}
.policy-form-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.permission-panel{margin-top:18px}
@media(max-width:760px){.policy-panel>header{flex-direction:column}.policy-form-grid{grid-template-columns:1fr}}
</style>
