<script setup lang="ts">
// 账号审核、状态、角色和单账号权限覆盖。层级与可授予范围仍由 API 复核。
import { computed, onMounted, reactive, ref } from "vue";
import { isSuperadmin, type InviteCode, type ManagedAccount, type PermissionMatrix } from "./contract";
import { api, session } from "./session";

const rows = ref<ManagedAccount[]>([]);
const total = ref(0);
const loading = ref(false);
const error = ref("");
const notice = ref("");
const filters = reactive({ q: "", status: "", role: "" });
const inviteOpen = ref(false);
const inviteRecordsOpen = ref(false);
const invites = ref<InviteCode[]>([]);
const invitesLoading = ref(false);
const inviteRole = ref("user");
const invite = ref<{ code: string; role: string } | null>(null);
const passwordOpen = ref(false);
const passwordTarget = ref<ManagedAccount | null>(null);
const newPassword = ref("");
const permissionOpen = ref(false);
const permissionTarget = ref<ManagedAccount | null>(null);
const matrix = ref<PermissionMatrix | null>(null);
const checked = reactive<Record<string, boolean>>({});
const current = computed(() => permissionTarget.value);
const canManageSuperadmins = computed(() => isSuperadmin(session.state.user));

const statusLabel: Record<string, string> = { pending: "待审核", active: "正常", disabled: "已禁用" };
const inviteStatus: Record<string, string> = { active: "有效", expired: "已过期", revoked: "已撤销", used: "已使用" };

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const result = await api.accounts(filters);
    rows.value = result.items;
    total.value = result.total;
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "读取账号失败";
  } finally {
    loading.value = false;
  }
}

async function act(account: ManagedAccount, action: "approve" | "enable" | "disable" | "unlock") {
  error.value = "";
  notice.value = "";
  try {
    if (action === "approve") await api.approveAccount(account.id);
    else if (action === "enable") await api.enableAccount(account.id);
    else if (action === "disable") await api.disableAccount(account.id);
    else await api.unlockAccount(account.id);
    notice.value = `${account.display_name || account.username} 已更新`;
    await load();
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "账号更新失败";
  }
}

async function changeRole(account: ManagedAccount, role: string) {
  if (role === account.role) return;
  error.value = "";
  try {
    await api.changeAccountRole(account.id, role);
    notice.value = `${account.username} 的角色已调整`;
    await load();
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "角色调整失败";
  }
}

function openPassword(account: ManagedAccount) {
  passwordTarget.value = account;
  newPassword.value = "";
  passwordOpen.value = true;
}

async function resetPassword() {
  if (!passwordTarget.value) return;
  if (newPassword.value.length < 8 || newPassword.value.length > 128) {
    error.value = "密码需为 8–128 位";
    return;
  }
  try {
    await api.resetAccountPassword(passwordTarget.value.id, newPassword.value);
    passwordOpen.value = false;
    notice.value = `${passwordTarget.value.username} 的密码已重置，原会话已撤销`;
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "重置密码失败";
  }
}

async function openPermissions(account: ManagedAccount) {
  error.value = "";
  if (!matrix.value) matrix.value = await api.roles();
  permissionTarget.value = account;
  const effective = new Set(account.permissions ?? []);
  for (const group of matrix.value.groups) {
    for (const item of group.items) checked[item.key] = effective.has(item.key);
  }
  permissionOpen.value = true;
}

async function savePermissions() {
  if (!permissionTarget.value || !matrix.value) return;
  const overrides: Record<string, boolean> = {};
  for (const group of matrix.value.groups) {
    for (const item of group.items) {
      const fallback = item.default[permissionTarget.value.role] ?? false;
      if (checked[item.key] !== fallback) overrides[item.key] = checked[item.key];
    }
  }
  try {
    const updated = await api.setAccountPermissions(permissionTarget.value.id, overrides);
    const index = rows.value.findIndex(item => item.id === updated.id);
    if (index >= 0) rows.value[index] = updated;
    permissionOpen.value = false;
    notice.value = `${updated.username} 的权限已保存`;
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "保存权限失败";
  }
}

async function createInvite() {
  try {
    const result = await api.createInvite(inviteRole.value);
    invite.value = { code: result.code || "", role: result.role };
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "生成邀请码失败";
  }
}

async function loadInvites() {
  invitesLoading.value = true;
  try {
    invites.value = (await api.invites()).items;
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "读取邀请记录失败";
  } finally {
    invitesLoading.value = false;
  }
}

function openInvites() {
  inviteRecordsOpen.value = true;
  void loadInvites();
}

async function revokeInvite(item: InviteCode) {
  try {
    await api.revokeInvite(item.id);
    await loadInvites();
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "撤销邀请码失败";
  }
}

function copyInvite() {
  if (!invite.value) return;
  void navigator.clipboard?.writeText(invite.value.code);
  notice.value = "邀请码已复制";
}

onMounted(load);
</script>

<template>
  <section class="bond-page">
    <header class="bond-page-heading">
      <div>
        <p class="bond-kicker">账号与审核</p>
        <h1>账号管理</h1>
        <p class="subtle">管理员处理普通账号；超级管理员可查看全部角色，并管理管理员和同级超级管理员的非角色状态。</p>
      </div>
      <div class="bond-page-actions">
        <el-button @click="openInvites">邀请记录</el-button>
        <el-button type="primary" @click="inviteOpen = true; invite = null; inviteRole = 'user'">生成邀请码</el-button>
      </div>
    </header>
    <div class="account-toolbar">
      <el-input v-model="filters.q" clearable placeholder="用户名或姓名" @keyup.enter="load" />
      <el-select v-model="filters.status" placeholder="全部状态" clearable>
        <el-option label="待审核" value="pending" />
        <el-option label="正常" value="active" />
        <el-option label="已禁用" value="disabled" />
      </el-select>
      <el-select v-if="canManageSuperadmins" v-model="filters.role" placeholder="全部角色" clearable>
        <el-option label="超级管理员" value="superadmin" />
        <el-option label="管理员" value="admin" />
        <el-option label="普通账号" value="user" />
      </el-select>
      <el-button @click="load">查询</el-button>
      <span class="subtle">共 {{ total }} 个可管理账号</span>
    </div>
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    <el-alert v-if="notice" :title="notice" type="success" :closable="false" show-icon />
    <el-table v-loading="loading" :data="rows" row-key="id" class="account-table">
      <el-table-column label="账号" min-width="170">
        <template #default="{ row }">
          <strong>{{ row.display_name }}</strong>
          <small>{{ row.username }}</small>
        </template>
      </el-table-column>
      <el-table-column label="角色" width="130">
        <template #default="{ row }">
          <select v-if="row.role !== 'superadmin'" class="bond-inline-select" :value="row.role"
            @change="changeRole(row, ($event.target as HTMLSelectElement).value)">
            <option value="user">普通账号</option>
            <option v-if="canManageSuperadmins" value="admin">管理员</option>
          </select>
          <el-tag v-else type="danger" effect="plain">超级管理员</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="100">
        <template #default="{ row }">
          <el-tag :type="row.status === 'active' ? 'success' : row.status === 'pending' ? 'warning' : 'info'">
            {{ statusLabel[row.status] }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="登录健康" min-width="150">
        <template #default="{ row }">
          <small>失败 {{ row.failed_logins }} 次</small>
          <small v-if="row.locked_until && row.locked_until * 1000 > Date.now()" class="danger-text">临时锁定</small>
          <small v-else>{{ row.last_login_at ? "最近已登录" : "尚未登录" }}</small>
        </template>
      </el-table-column>
      <el-table-column label="操作" min-width="330">
        <template #default="{ row }">
          <el-button v-if="row.status === 'pending'" size="small" type="success" @click="act(row, 'approve')">审核通过</el-button>
          <el-button v-if="row.status === 'disabled'" size="small" type="success" @click="act(row, 'enable')">启用</el-button>
          <el-button v-if="row.status === 'active'" size="small" @click="act(row, 'disable')">禁用</el-button>
          <el-button v-if="row.locked_until && row.locked_until * 1000 > Date.now()" size="small" @click="act(row, 'unlock')">解锁</el-button>
          <el-button size="small" @click="openPassword(row)">重置密码</el-button>
          <el-button v-if="row.role !== 'superadmin'" size="small" @click="openPermissions(row)">权限</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog v-model="inviteOpen" title="生成邀请码" width="480px">
      <template v-if="!invite">
        <p class="subtle">邀请码 7 天有效，只可使用一次。注册账号默认待审核。</p>
        <el-select v-model="inviteRole">
          <el-option label="普通账号" value="user" />
          <el-option label="管理员" value="admin" />
        </el-select>
      </template>
      <template v-else>
        <p>一次性邀请码（{{ invite.role === "admin" ? "管理员" : "普通账号" }}）</p>
        <code class="invite-code">{{ invite.code }}</code>
      </template>
      <template #footer>
        <template v-if="!invite">
          <el-button type="primary" @click="createInvite">生成</el-button>
        </template>
        <template v-else>
          <el-button @click="inviteOpen = false">关闭</el-button>
          <el-button type="primary" @click="copyInvite">复制</el-button>
        </template>
      </template>
    </el-dialog>

    <el-dialog v-model="inviteRecordsOpen" title="邀请记录" width="760px">
      <el-table v-loading="invitesLoading" :data="invites" row-key="id">
        <el-table-column prop="creator" label="创建者" min-width="120" />
        <el-table-column label="角色" width="110">
          <template #default="{ row }">{{ row.role === "admin" ? "管理员" : "普通账号" }}</template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }"><el-tag :type="row.status === 'active' ? 'success' : 'info'">{{ inviteStatus[row.status] }}</el-tag></template>
        </el-table-column>
        <el-table-column label="过期时间" min-width="170">
          <template #default="{ row }">{{ new Date(row.expires_at * 1000).toLocaleString("zh-CN", { hour12: false }) }}</template>
        </el-table-column>
        <el-table-column prop="used_by" label="使用账号" min-width="120" />
        <el-table-column label="操作" width="90">
          <template #default="{ row }"><el-button v-if="row.revokable" size="small" @click="revokeInvite(row)">撤销</el-button></template>
        </el-table-column>
      </el-table>
    </el-dialog>

    <el-dialog v-model="passwordOpen" title="重置密码" width="440px">
      <p class="subtle">{{ passwordTarget?.username }} 的所有会话会立即失效。</p>
      <el-input v-model="newPassword" type="password" show-password placeholder="新密码，8–128 位" />
      <template #footer>
        <el-button @click="passwordOpen = false">取消</el-button>
        <el-button type="primary" @click="resetPassword">确认重置</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="permissionOpen" :title="'权限 · ' + (current?.display_name || '')" width="720px">
      <p class="subtle">勾选为有效权限。当前账号没有的权限不可新增，但可撤销目标账号的默认权限。</p>
      <div v-for="group in matrix?.groups" :key="group.group" class="permission-group">
        <h3>{{ group.group }}</h3>
        <el-checkbox v-for="item in group.items" :key="item.key" v-model="checked[item.key]"
          :disabled="!item.assignable && !checked[item.key]">
          {{ item.label }}
        </el-checkbox>
      </div>
      <template #footer>
        <el-button @click="permissionOpen = false">取消</el-button>
        <el-button type="primary" @click="savePermissions">保存权限</el-button>
      </template>
    </el-dialog>
  </section>
</template>
