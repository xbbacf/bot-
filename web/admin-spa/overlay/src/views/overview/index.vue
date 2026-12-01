<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { NCard, NGrid, NGi, NSpin } from 'naive-ui';
import { hhmmss, qb } from '@/service/qqbot';

defineOptions({ name: 'Overview' });

const loading = ref(true);
const err = ref('');
const ov = ref<any>({});
const events = ref<any[]>([]);
const features = ref<{ name: string; n: number }[]>([]);

const totals = computed<any>(() => ov.value.totals || {});
const lat = computed<any>(() => ov.value.latency || {});
const traffic = computed<[number, number][]>(() => ov.value.traffic || []);

const sent = computed(() => (totals.value.deliveries_ok || 0) + (totals.value.deliveries_fail || 0));
const okRate = computed(() => (sent.value ? ((totals.value.deliveries_ok || 0) / sent.value) * 100 : 100));
const msgs = computed(() => traffic.value.reduce((a, [, n]) => a + n, 0));

function latText(v?: number | null) {
  if (v == null) return '—';
  return v >= 3000 ? '>3s' : `${v} ms`;
}
function latToneClass(v?: number | null) {
  if (v == null) return '';
  if (v <= 200) return 'text-green-600';
  if (v <= 800) return 'text-orange-500';
  return 'text-red-500';
}

const cards = computed(() => [
  {
    label: '近 30 分钟事件',
    value: String(msgs.value),
    caption: `每分钟约 ${(msgs.value / 30).toFixed(1)} 条`,
    cls: ''
  },
  {
    label: '投递成功率',
    value: `${okRate.value.toFixed(1)}%`,
    caption: `${totals.value.deliveries_ok || 0} 成功 / ${sent.value} 次`,
    cls: okRate.value >= 99 ? 'text-green-600' : okRate.value >= 95 ? 'text-orange-500' : 'text-red-500'
  },
  {
    label: 'P50 延迟',
    value: latText(lat.value.p50),
    caption: '一半的回复快于此',
    cls: latToneClass(lat.value.p50)
  },
  {
    label: 'P95 延迟',
    value: latText(lat.value.p95),
    caption: '长尾体验看这个',
    cls: latToneClass(lat.value.p95)
  },
  {
    label: '错误率',
    value: `${ov.value.error_rate ?? 0}%`,
    caption: '失败 / 全部投递',
    cls:
      (ov.value.error_rate || 0) <= 1
        ? 'text-green-600'
        : (ov.value.error_rate || 0) <= 5
          ? 'text-orange-500'
          : 'text-red-500'
  },
  {
    label: '未知送达',
    value: String(totals.value.delivery_unknown ?? 0),
    caption: '超时等不确定结果',
    cls: totals.value.delivery_unknown ? 'text-orange-500' : ''
  },
  {
    label: '每天事件总量',
    value: String(totals.value.events ?? 0),
    caption: '累计收到',
    cls: ''
  },
  {
    label: '延迟样本',
    value: String(lat.value.n ?? 0),
    caption: '用于算分位数',
    cls: ''
  }
]);

const topTypes = computed(() =>
  Object.entries(ov.value.by_type || {})
    .map(([k, v]) => ({ name: k, n: Number(v) || 0 }))
    .sort((a, b) => b.n - a.n)
    .slice(0, 8)
);
const topErrors = computed(() =>
  Object.entries(ov.value.by_error || {})
    .map(([k, v]) => ({ name: k, n: Number(v) || 0 }))
    .sort((a, b) => b.n - a.n)
    .slice(0, 8)
);
const topFeatures = computed(() => [...features.value].sort((a, b) => b.n - a.n).slice(0, 8));

function barWidth(n: number, list: { n: number }[]) {
  const max = Math.max(1, ...list.map(x => x.n));
  return `${Math.max(2, (n / max) * 100)}%`;
}

const sparkMax = computed(() => Math.max(1, ...traffic.value.map(([, n]) => n)));
function sparkHeight(n: number) {
  return `${Math.max(2, Math.round((n / sparkMax.value) * 100))}%`;
}
const axis = computed(() => {
  if (!traffic.value.length) return ['', ''];
  const f = (ts: number) => new Date(ts * 1000).toTimeString().slice(0, 5);
  return [f(traffic.value[0][0]), f(traffic.value[traffic.value.length - 1][0])];
});

const health = computed(() => [
  ['运行模式', ov.value.mode],
  ['Webhook 路径', ov.value.webhook_path],
  ['后台 ACK', ov.value.background_ack ? '开启' : '关闭'],
  ['Redis', ov.value.redis ? '已连接' : '未启用'],
  ['沙箱', ov.value.sandbox ? '是' : '否'],
  ['健康检查', ov.value.health && ov.value.health.ok ? 'ok' : '异常']
]);

async function load() {
  try {
    const [o, e, f] = await Promise.all([qb.overview(), qb.events(8), qb.features()]);
    ov.value = o;
    events.value = e.items || [];
    features.value = f.items || [];
    err.value = '';
  } catch (e: any) {
    err.value = e?.message || '加载失败';
  } finally {
    loading.value = false;
  }
}

let timer: any = null;
onMounted(() => {
  load();
  timer = setInterval(load, 30000);
});
onBeforeUnmount(() => {
  if (timer) clearInterval(timer);
});
</script>

<template>
  <div>
    <div v-if="err" class="mb-12px rd-6px bg-red-50 px-12px py-8px text-13px text-red-600">{{ err }}</div>

    <NGrid :x-gap="12" :y-gap="12" cols="2 s:2 m:4" responsive="screen">
      <NGi v-for="c in cards" :key="c.label">
        <NCard size="small" :bordered="true">
          <div class="text-12px text-gray-500">{{ c.label }}</div>
          <div class="mt-4px text-24px font-600" :class="c.cls">{{ c.value }}</div>
          <div class="mt-2px text-11px text-gray-400">{{ c.caption }}</div>
        </NCard>
      </NGi>
    </NGrid>

    <div class="mt-12px grid grid-cols-1 gap-12px xl:grid-cols-3">
      <NCard size="small" title="最近 30 分钟流量" :bordered="true" class="xl:col-span-1">
        <template #header-extra>
          <span class="text-12px text-gray-500">{{ msgs }} 条</span>
        </template>
        <div v-if="!traffic.length" class="py-20px text-center text-13px text-gray-400">还没有流量</div>
        <div v-else>
          <div class="flex h-110px items-end gap-2px">
            <div
              v-for="([ts, n], i) in traffic"
              :key="ts + '-' + i"
              class="flex-1 rd-t-2px"
              :class="n ? 'bg-primary' : 'bg-gray-200'"
              :style="{ height: sparkHeight(n) }"
              :title="`${n} 条`"
            />
          </div>
          <div class="mt-6px flex justify-between text-11px text-gray-400">
            <span>{{ axis[0] }}</span><span>{{ axis[1] }}</span>
          </div>
        </div>
      </NCard>

      <NCard size="small" title="事件类型 Top" :bordered="true">
        <div v-if="!topTypes.length" class="py-20px text-center text-13px text-gray-400">还没有事件</div>
        <div v-for="t in topTypes" :key="t.name" class="mb-8px">
          <div class="mb-2px flex justify-between text-12px">
            <span class="truncate text-gray-600 dark:text-gray-300">{{ t.name }}</span>
            <span class="ml-8px text-gray-500">{{ t.n }}</span>
          </div>
          <div class="h-6px overflow-hidden rd-full bg-gray-100 dark:bg-gray-700">
            <div class="h-full rd-full bg-primary" :style="{ width: barWidth(t.n, topTypes) }" />
          </div>
        </div>
      </NCard>

      <NCard size="small" title="功能使用 Top" :bordered="true">
        <div v-if="!topFeatures.length" class="py-20px text-center text-13px text-gray-400">还没有可统计的指令</div>
        <div v-for="t in topFeatures" :key="t.name" class="mb-8px">
          <div class="mb-2px flex justify-between text-12px">
            <span class="truncate text-gray-600 dark:text-gray-300">{{ t.name }}</span>
            <span class="ml-8px text-gray-500">{{ t.n }}</span>
          </div>
          <div class="h-6px overflow-hidden rd-full bg-gray-100 dark:bg-gray-700">
            <div class="h-full rd-full bg-green-500" :style="{ width: barWidth(t.n, topFeatures) }" />
          </div>
        </div>
      </NCard>
    </div>

    <div class="mt-12px grid grid-cols-1 gap-12px xl:grid-cols-3">
      <NCard size="small" title="错误码 Top" :bordered="true">
        <div v-if="!topErrors.length" class="py-20px text-center text-13px text-gray-400">没有错误，很稳</div>
        <div v-for="t in topErrors" :key="t.name" class="mb-8px">
          <div class="mb-2px flex justify-between text-12px">
            <span class="truncate text-gray-600 dark:text-gray-300">{{ t.name }}</span>
            <span class="ml-8px text-gray-500">{{ t.n }}</span>
          </div>
          <div class="h-6px overflow-hidden rd-full bg-gray-100 dark:bg-gray-700">
            <div class="h-full rd-full bg-red-500" :style="{ width: barWidth(t.n, topErrors) }" />
          </div>
        </div>
      </NCard>

      <NCard size="small" title="系统状态" :bordered="true">
        <div v-for="[k, v] in health" :key="k" class="flex justify-between border-b border-gray-100 py-6px text-12px last:border-0 dark:border-gray-700">
          <span class="text-gray-500">{{ k }}</span>
          <span class="font-mono text-gray-700 dark:text-gray-200">{{ v ?? '—' }}</span>
        </div>
      </NCard>

      <NCard size="small" title="最近事件" :bordered="true">
        <div v-if="!events.length" class="py-20px text-center text-13px text-gray-400">还没有事件</div>
        <div
          v-for="(e, i) in events"
          :key="i"
          class="flex gap-8px border-b border-gray-100 py-6px text-12px last:border-0 dark:border-gray-700"
        >
          <span class="shrink-0 text-gray-400">{{ hhmmss(e.ts) }}</span>
          <span class="shrink-0 text-gray-600 dark:text-gray-300">{{ e.type }}</span>
          <span class="truncate text-gray-400">{{ e.content || e.msg_id || '' }}</span>
        </div>
      </NCard>
    </div>

    <div v-if="loading" class="py-20px text-center"><NSpin size="small" /></div>
  </div>
</template>
