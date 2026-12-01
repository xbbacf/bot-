<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { NButton, NCard, NCheckbox, NTag } from 'naive-ui';
import { hhmmss, mask, qb } from '@/service/qqbot';

defineOptions({ name: 'Deliveries' });

const items = ref<any[]>([]);
const unknownOnly = ref(false);
const loading = ref(false);
const err = ref('');
const showFull = ref<Record<number, boolean>>({});

async function load() {
  loading.value = true;
  try {
    const r = await qb.deliveries(unknownOnly.value);
    items.value = r.items || [];
    showFull.value = {};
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
  <NCard size="small" title="投递">
    <template #header-extra>
      <div class="flex items-center gap-10px">
        <NCheckbox v-model:checked="unknownOnly" @update:checked="load">只看未知送达</NCheckbox>
        <NButton size="small" :loading="loading" @click="load">刷新</NButton>
      </div>
    </template>

    <div v-if="err" class="mb-8px text-13px text-red-600">{{ err }}</div>
    <div v-if="!items.length" class="py-30px text-center text-13px text-gray-400">还没有投递记录</div>

    <div v-else class="max-h-70vh overflow-auto text-12px">
      <div
        v-for="(d, i) in items"
        :key="i"
        class="flex items-start gap-8px border-b border-gray-100 py-6px dark:border-gray-700"
      >
        <span class="w-60px shrink-0 font-mono text-11px text-gray-400">{{ hhmmss(d.ts) }}</span>
        <NTag size="tiny" :type="d.ok ? 'success' : 'error'">{{ d.ok ? 'ok' : 'fail' }}</NTag>
        <span class="w-80px shrink-0 truncate text-gray-500">{{ d.kind }}</span>
        <div class="min-w-0 flex-1">
          <span
            class="cursor-pointer border-b border-dashed border-gray-300 font-mono"
            title="点一下显示完整 ID"
            @click="showFull[i] = !showFull[i]"
          >{{ showFull[i] ? (d.target_full || d.target || '—') : (d.target || mask(d.target_full)) }}</span>
          <span class="text-gray-400"> {{ d.preview || d.reason || '' }}</span>
          <span v-if="d.code" class="ml-6px text-11px text-red-500">{{ d.code }}</span>
        </div>
      </div>
    </div>
  </NCard>
</template>
