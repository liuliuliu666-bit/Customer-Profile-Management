<script setup lang="ts">
// 批传上级目录选择器。鼠标拖划、Shift 和全选都更新同一份限额检查后的清单。
import { computed, onMounted, onBeforeUnmount, ref, shallowRef } from "vue";
import { companyFolderLimit, maxBatchCases, type DirectoryGroup } from "./batch-directory";
import { folderIdentity } from "./material-selection";
import { folderLimitMessage, proposeFolderRange } from "./folder-range";

const props = defineProps<{ groups: DirectoryGroup[]; added: DirectoryGroup[] }>();
const emit = defineEmits<{ close: []; confirm: [groups: DirectoryGroup[]] }>();
const list = ref<HTMLUListElement>();
const checked = shallowRef<ReadonlySet<string>>(new Set());
const limitMessage = ref("");
const collator = new Intl.Collator("zh-CN", { numeric: true, sensitivity: "base" });
const rows = computed(() => {
  const names = new Set(props.added.map(group => folderIdentity(group.name)));
  return [...props.groups].sort((a, b) => collator.compare(a.name, b.name) || (a.key < b.key ? -1 : a.key > b.key ? 1 : 0))
    .map(group => {
      const name = folderIdentity(group.name);
      const disabled = !group.files.length ? "没有可上传材料" : names.has(name) ? "已添加或同名目录" : companyFolderLimit(group);
      if (!disabled) names.add(name);
      return { group, disabled };
    });
});
const keys = computed(() => rows.value.map(row => row.disabled ? null : row.group.key));
const count = computed(() => props.added.length + checked.value.size);
let anchor: number | undefined;
let suppressClick = false;
let frame = 0;
let gesture: {
  pointer: number; start: number; firstY: number; x: number; y: number;
  baseline: ReadonlySet<string>; add: boolean; active: boolean; last?: number;
} | undefined;

function applyRange(baseline: ReadonlySet<string>, start: number, end: number, add: boolean) {
  const { total, selection } = proposeFolderRange(keys.value, baseline, start, end, add, props.added.length, maxBatchCases);
  if (!selection) {
    limitMessage.value = folderLimitMessage(total, count.value, maxBatchCases);
    return false;
  }
  limitMessage.value = "";
  checked.value = selection;
  return true;
}

function activate(index: number, event: MouseEvent) {
  if (suppressClick && event.detail > 0) {
    suppressClick = false;
    return;
  }
  const key = keys.value[index];
  if (!key) return;
  if (event.shiftKey && anchor !== undefined) {
    applyRange(checked.value, anchor, index, true);
  } else if (applyRange(checked.value, index, index, !checked.value.has(key))) {
    anchor = index;
  }
}

function selectAll() {
  if (applyRange(checked.value, 0, keys.value.length - 1, true)) anchor = undefined;
}

function clear() {
  checked.value = new Set();
  limitMessage.value = "";
  anchor = undefined;
}

function press(index: number, event: PointerEvent) {
  suppressClick = false;
  const key = keys.value[index];
  if (!key || event.pointerType !== "mouse" || event.button !== 0 || event.shiftKey) return;
  gesture = { pointer: event.pointerId, start: index, firstY: event.clientY, x: event.clientX, y: event.clientY,
    baseline: checked.value, add: !checked.value.has(key), active: false };
}

function stop() {
  if (gesture?.active) suppressClick = true;
  gesture = undefined;
  cancelAnimationFrame(frame);
  frame = 0;
}

function release(event: PointerEvent) {
  if (event.pointerId !== gesture?.pointer) return;
  if (event.type === "pointerup" && gesture.active) {
    cancelAnimationFrame(frame);
    dragFrame();
  }
  stop();
}

function move(event: PointerEvent) {
  if (!gesture || event.pointerId !== gesture.pointer) return;
  if (!(event.buttons & 1)) {
    stop();
    return;
  }
  gesture.x = event.clientX;
  gesture.y = event.clientY;
  // 等鼠标确实拖动后才接管。普通点击仍交给按钮和键盘原生行为。
  if (!gesture.active && Math.abs(gesture.y - gesture.firstY) >= 5) {
    gesture.active = true;
    anchor = gesture.start;
  }
  if (gesture.active && !frame) frame = requestAnimationFrame(dragFrame);
}

function dragFrame() {
  frame = 0;
  const current = gesture;
  const element = list.value;
  if (!current?.active || !element) return;
  const bounds = element.getBoundingClientRect();
  if (current.x >= bounds.left && current.x < bounds.right) {
    const edge = 38;
    const offset = current.y < bounds.top + edge ? current.y - bounds.top - edge
      : current.y > bounds.bottom - edge ? current.y - bounds.bottom + edge : 0;
    if (offset) element.scrollTop += Math.sign(offset) * Math.min(20, Math.ceil(Math.abs(offset) / 3));
    // 在滚动容器中重新命中当前行，元素滚走后仍按原始锚点计算连续区间。
    const y = Math.min(bounds.bottom - 2, Math.max(bounds.top + 2, current.y));
    const hit = document.elementFromPoint(bounds.left + 12, y)?.closest<HTMLElement>("[data-folder-row]");
    if (hit && element.contains(hit)) {
      const index = Number(hit.dataset.folderRow);
      if (index !== current.last) {
        current.last = index;
        applyRange(current.baseline, current.start, index, current.add);
      }
    }
  }
  frame = requestAnimationFrame(dragFrame);
}

function confirm() {
  stop();
  if (checked.value.size && count.value <= maxBatchCases) {
    emit("confirm", rows.value.filter(row => checked.value.has(row.group.key)).map(row => row.group));
  }
}

onMounted(() => {
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", release);
  window.addEventListener("pointercancel", release);
  window.addEventListener("blur", stop);
});
onBeforeUnmount(() => {
  stop();
  window.removeEventListener("pointermove", move);
  window.removeEventListener("pointerup", release);
  window.removeEventListener("pointercancel", release);
  window.removeEventListener("blur", stop);
});
</script>

<template>
  <el-dialog :model-value="true" title="选择公司文件夹" width="min(600px, 92vw)" @update:model-value="!$event && emit('close')">
    <p class="subtle">按住一行拖划，或按 Shift 点击两端。已添加的目录计入本批上限。</p>
    <div class="bond-parent-selection-actions">
      <div class="bond-actions">
        <el-button link type="primary" @click="selectAll">全选可用目录</el-button>
        <el-button link @click="clear">清空选择</el-button>
      </div>
      <strong role="status">已选 {{ count }} / {{ maxBatchCases }}</strong>
    </div>
    <el-alert v-if="limitMessage" class="bond-parent-limit" :title="limitMessage" type="warning" :closable="false" show-icon />
    <ul ref="list" class="bond-parent-folder-list" aria-label="公司子目录">
      <li v-for="(row, index) in rows" :key="row.group.key" :data-folder-row="index">
        <button type="button" role="checkbox" class="bond-parent-folder-row" :disabled="!!row.disabled"
          :aria-checked="checked.has(row.group.key)" @pointerdown="press(index, $event)" @click="activate(index, $event)">
          <span class="bond-parent-check" aria-hidden="true">{{ checked.has(row.group.key) ? "✓" : "" }}</span>
          <span>{{ row.group.name }}</span>
          <small class="subtle">{{ row.disabled || row.group.files.length + " 份材料" }}</small>
        </button>
      </li>
    </ul>
    <template #footer>
      <el-button @click="emit('close')">取消</el-button>
      <el-button type="primary" :disabled="!checked.size" @click="confirm">添加 {{ checked.size }} 个目录</el-button>
    </template>
  </el-dialog>
</template>
