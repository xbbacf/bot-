<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { NButton, NCard, NTag } from 'naive-ui';
import { hhmmss, qb } from '@/service/qqbot';

defineOptions({ name: 'Audit' });

const items = ref<any[]>([]);
const loading = ref(false);
const err = ref('');

async function load() {
  loading.value = true;
  try {
    const r = await qb.audit();
    items.value = r.items || [];
    err.value = '';
  } catch (e: any) {
    err.value = e?.message || '加载失败';
  } finally {
    loading.value = false;
  }
}
onMounted(load);
</script>

<template>
  <NCard size="small" title="审计">
    <template #header-extra>
      <NButton size="small" :loading="loading" @click="load">刷新</NButton>
    </template>

    <div v-if="err" class="mb-8px text-13px text-red-600">{{ err }}</div>
    <div v-if="!items.length" class="py-30px text-center text-13px text-gray-400">还没有审计记录</div>

    <div v-else class="max-h-70vh overflow-auto text-12px">
      <div
        v-for="(a, i) in items"
        :key="i"
        class="flex items-start gap-8px border-b border-gray-100 py-6px dark:border-gray-700"
      >
        <span class="w-60px shrink-0 font-mono text-11px text-gray-400">{{ hhmmss(a.ts) }}</span>
        <NTag size="tiny" :type="a.ok ? 'info' : 'error'">{{ a.action }}</NTag>
        <span class="text-gray-600 dark:text-gray-300">{{ a.actor || '—' }}</span>
        <span class="min-w-0 flex-1 truncate text-gray-400">{{ a.result || '' }}</span>
      </div>
    </div>
  </NCard>
</template>
