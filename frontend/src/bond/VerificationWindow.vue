<script setup lang="ts">
/** 地址核验专用的 OpenCorporates 远程窗口。只把人工操作送到当前验证任务。 */
import { onBeforeUnmount, onMounted, ref } from "vue";
import { api } from "./session";
import { BondHttpError } from "./contract";

const props = defineProps<{
  item: number; challenge: number; token: string; caseNo: string; busy: boolean; receipt: string;
}>();
const emit = defineEmits<{ close: []; resume: [] }>();
const screen = ref<HTMLImageElement>();
const frame = ref("");
const host = ref("opencorporates.com");
const failure = ref("");
const pending = ref(false);
const controller = new AbortController();
let timer: ReturnType<typeof setTimeout>;
let stopped = false;
let sending = false;
let autoSubmitted = false;
const events: Record<string, unknown>[] = [];

// 导航过程中截图可能短暂失败。只重试取图，丢弃失败期间的输入，避免发到下一页。
async function transmit(event: Record<string, unknown>) {
  for (let attempt = 0; ; attempt++) {
    try {
      return await api.addressChallengeView(props.item, props.challenge, props.token, event,
        AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]));
    } catch (error) {
      const transient = error instanceof BondHttpError &&
        (error.status === 503 || error.status === 0 || error.message.includes("暂时无法操作验证页"));
      if (stopped || event.type !== "frame" || !transient || attempt >= 2) throw error;
      events.length = 0;
      frame.value = "";
      await new Promise(resolve => setTimeout(resolve, 600));
      if (stopped) throw error;
    }
  }
}

// 一次只发送一个事件，避免输入顺序颠倒。失败时丢弃剩余操作，禁止自动重放。
async function send() {
  if (sending || stopped) return;
  sending = true;
  clearTimeout(timer);
  try {
    do {
      const event = events.shift() || { type: "frame" };
      const result = await transmit(event);
      if (stopped) return;
      if (result.host) host.value = result.host;
      if (result.image) frame.value = "data:image/jpeg;base64," + result.image;
      // 原查询结果已返回时只提交一次，Worker 仍会复查当前标签页和任务。
      if (result.result_ready && !props.busy && !autoSubmitted && !events.length) {
        autoSubmitted = true;
        emit("resume");
      }
      if (!events.length && event.type !== "frame") events.push({ type: "frame" });
    } while (events.length);
    pending.value = false;
    timer = setTimeout(send, document.hidden ? 4000 : 900);
  } catch (error) {
    if (!stopped) {
      failure.value = (error as Error).message;
      stop();
    }
  } finally {
    sending = false;
  }
}

function enqueue(event: Record<string, unknown>) {
  if (stopped || props.busy || !frame.value) return;
  pending.value = true;
  events.push(event);
  void send();
}
function click(event: MouseEvent) {
  const image = screen.value!;
  image.focus({ preventScroll: true });
  const box = image.getBoundingClientRect();
  enqueue({ type: "click", x: (event.clientX - box.left) / box.width, y: (event.clientY - box.top) / box.height });
}
function key(event: KeyboardEvent) {
  if (event.ctrlKey || event.metaKey || event.altKey || event.key === "Tab") return;
  if (event.key.length === 1) enqueue({ type: "text", text: event.key });
  else if (["Enter", "Backspace", "Delete", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Escape"].includes(event.key))
    enqueue({ type: "key", key: event.key });
  else return;
  event.preventDefault();
}
function stop() {
  stopped = true;
  events.length = 0;
  clearTimeout(timer);
  controller.abort();
  frame.value = "";
}
onMounted(send);
onBeforeUnmount(stop);
</script>

<template>
  <el-dialog :model-value="true" append-to-body width="min(96vw, 1220px)" top="3vh"
    title="OpenCorporates 人工验证" :close-on-click-modal="false" :close-on-press-escape="false"
    @close="emit('close')">
    <div class="oc-line"><strong>{{ caseNo }}</strong><span>服务器浏览器 · {{ host }}</span></div>
    <p v-if="!failure" class="oc-help">如出现 Verify and continue，请在画面内点击。检查页未跳转时可点 here。返回原查询结果后将自动继续此档，也可手动继续。窗口有效期 10 分钟。</p>
    <el-alert v-if="failure" type="warning" :closable="false" :title="failure" />
    <img v-else-if="frame" ref="screen" :src="frame" class="oc-screen" tabindex="0"
      alt="OpenCorporates 验证页面，点击画面后可键入" draggable="false"
      @click="click" @keydown="key" @wheel.prevent="enqueue({ type: 'scroll', dy: $event.deltaY > 0 ? 380 : -380 })" />
    <p v-else role="status">正在连接服务器浏览器…</p>
    <template #footer>
      <div class="oc-line">
        <span role="status">{{ failure ? "" : receipt }}</span>
        <div>
          <el-button @click="emit('close')">关闭窗口</el-button>
          <el-button type="primary" :loading="busy" :disabled="pending || !frame" @click="emit('resume')">已完成验证，继续此档</el-button>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.oc-screen { display:block; margin:auto; width:min(100%, 94vh); height:auto; cursor:pointer; outline:1px solid #d9e2ed; }
.oc-screen:focus { outline:2px solid #2563eb; }
.oc-help { color:#526275; margin:6px 0 14px; }
.oc-line { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; text-align:left; }
</style>
