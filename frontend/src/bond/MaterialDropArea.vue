<!-- src/bond intake drop target. Traversal belongs to this mounted view; only a
     complete, current selection is emitted to the single form or batch store. -->
<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from "vue";
import { droppedMaterials, type MaterialSelection } from "./material-selection";
import { session } from "./session";

const props = defineProps<{ disabled?: boolean; dropDisabled?: boolean; label: string; hint?: string; pickerLabel: string }>();
const emit = defineEmits<{ pick: []; selected: [materials: MaterialSelection]; error: [message: string]; reading: [busy: boolean] }>();
const reading = ref(false);
const dragDepth = ref(0);
let request: AbortController | undefined;

function enter(event: DragEvent) {
  if (!props.disabled && !props.dropDisabled && !reading.value && event.dataTransfer?.types.includes("Files")) dragDepth.value++;
}

function leave() { dragDepth.value = Math.max(0, dragDepth.value - 1); }

async function drop(event: DragEvent) {
  dragDepth.value = 0;
  if (props.disabled || props.dropDisabled || reading.value || !event.dataTransfer) return;
  const operation = new AbortController();
  request = operation;
  reading.value = true;
  emit("reading", true);
  try {
    const result = await droppedMaterials(event.dataTransfer, operation.signal);
    if (operation.signal.aborted) return;
    if (result.entries.length || result.excluded.length) emit("selected", result);
    else emit("error", "未读取到可用的材料，请重新拖入或使用选择器。");
  } catch (failure) {
    if (!operation.signal.aborted) emit("error", failure instanceof Error ? failure.message : "无法读取拖入的材料");
  } finally {
    if (request === operation) {
      request = undefined;
      reading.value = false;
      emit("reading", false);
    }
  }
}

function stop() { dragDepth.value = 0; request?.abort(); }
watch(() => session.state.epoch, stop, { flush: "sync" });
onBeforeUnmount(stop);
</script>

<template>
  <div class="bond-material-drop" :class="{ 'is-dragging': dragDepth > 0 && !disabled }" :aria-label="label" :aria-busy="reading"
    @dragenter.prevent="enter" @dragleave="leave" @dragover.prevent @drop.prevent="drop">
    <button type="button" class="bond-material-trigger" :aria-label="pickerLabel" :disabled="disabled || reading" @click="emit('pick')" />
    <span class="bond-material-icon" aria-hidden="true">↑</span>
    <p class="bond-material-title" role="status">{{ reading ? "正在读取拖入的材料…" : label }}</p>
    <p v-if="hint" class="bond-material-hint subtle">{{ hint }}</p>
    <div class="bond-material-buttons">
      <span class="el-button el-button--primary is-plain" :class="{ 'is-disabled': disabled || reading }" aria-hidden="true">{{ pickerLabel }}</span>
      <slot />
    </div>
  </div>
</template>
