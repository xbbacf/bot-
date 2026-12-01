<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue';
import { NButton, NCard, NRadioButton, NRadioGroup } from 'naive-ui';
import { hhmmss, qb } from '@/service/qqbot';

defineOptions({ name: 'Live' });

interface Item {
  ts: number;
  kind: string;
  tag: string;
  text: string;
}

const items = ref<Item[]>([]);
const filter = ref<'all' | 'event' | 'delivery' | 'audit'>('all');
const paused = ref(false);
const connected = ref(false);
let es: EventSource | null = null;

function push(kind: string, d: any) {
  if (paused.value) return;
  if (filter.value !== 'all' && filter.value !== kind) return;
  let tag = '';
  let text = '';
  if (kind === 'event') {
    tag = d.type || '事件';
    text = d.content || d.msg_id || '';
  } else if (kind === 'delivery') {
    tag = '投递';
    text = `${d.ok ? 'ok' : 'fail'} ${d.kind || ''} ${d.preview || d.reason || ''}`;
  } else {
    tag = '审计';
    text = `${d.action || ''} ${d.actor || ''} ${d.result || ''}`;
  }
  items.value.unshift({ ts: d.ts, kind, tag, text });
  if (items.value.length > 120) items.value.length = 120;
}

onMounted(() => {
  es = qb.stream();
  es.onopen = () => {
    connected.value = true;
  };
  es.onerror = () => {
    connected.value = false;
  };
  es.onmessage = e => {
    let msg: any;
    try {
      msg = JSON.parse(e.data);
    } catch {
      return;
    }
    push(msg.kind, msg.data || {});
  };
});
onBeforeUnmount(() => {
  es?.close();
});

function cls(kind: string) {
  if (kind === 'delivery') return 'text-green-600';
  if (kind === 'audit') return 'text-blue-600';
  return 'text-gray-600 dark:text-gray-300';
}
</script>

<template>
  <NCard size="small" title="实时流">
    <template #header-extra>
      <div class="flex items-center gap-8px">
        <span class="text-12px" :class="connected ? 'text-green-600' : 'text-orange-500'">
          {{ connected ? '已连接' : '未连接' }}
        </span>
        <NRadioGroup v-model:value="filter" size="small">
          <NRadioButton value="all">全部</NRadioButton>
          <NRadioButton value="event">事件</NRadioButton>
          <NRadioButton value="delivery">投递</NRadioButton>
          <NRadioButton value="audit">审计</NRadioButton>
        </NRadioGroup>
        <NButton size="tiny" @click="paused = !paused">{{ paused ? '继续' : '暂停' }}</NButton>
        <NButton size="tiny" @click="items = []">清空</NButton>
      </div>
    </template>

    <div v-if="!items.length" class="py-30px text-center text-13px text-gray-400">
      等一会儿。群里发句话、点个按钮，这里就会滚出来。
    </div>
    <div v-else class="max-h-60vh overflow-auto">
      <div
        v-for="(it, i) in items"
        :key="i"
        class="flex gap-8px border-b border-gray-100 py-6px text-12px last:border-0 dark:border-gray-700"
      >
        <span class="shrink-0 font-mono text-11px text-gray-400">{{ hhmmss(it.ts) }}</span>
        <span class="shrink-0" :class="cls(it.kind)">{{ it.tag }}</span>
        <span class="truncate text-gray-500">{{ it.text }}</span>
      </div>
    </div>
  </NCard>
</template>
