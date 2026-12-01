<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { NButton, NCard, NInput } from 'naive-ui';
import { hhmmss, mask, qb } from '@/service/qqbot';

defineOptions({ name: 'Events' });

const items = ref<any[]>([]);
const type = ref('');
const loading = ref(false);
const err = ref('');
const openIdx = ref<number | null>(null);
const showFull = ref<Record<number, boolean>>({});

async function load() {
  loading.value = true;
  try {
    const r = await qb.events(100, type.value.trim());
    items.value = r.items || [];
    openIdx.value = null;
    showFull.value = {};
    err.value = '';
  } catch (e: any) {
    err.value = e?.message || '加载失败';
  } finally {
    loading.value = false;
  }
}

onMounted(load);

function toggleFull(i: number) {
  showFull.value[i] = !showFull.value[i];
}
</script>

<template>
  <NCard size="small" title="事件">
    <template #header-extra>
      <div class="flex items-center gap-8px">
        <NInput v-model:value="type" size="small" placeholder="按类型过滤，如 GROUP_MESSAGE_CREATE" style="width: 240px" @keyup.enter="load" />
        <NButton size="small" :loading="loading" @click="load">刷新</NButton>
      </div>
    </template>

    <div v-if="err" class="mb-8px text-13px text-red-600">{{ err }}</div>

    <div v-if="!items.length" class="py-30px text-center text-13px text-gray-400">没有匹配的事件</div>

    <div v-else class="max-h-65vh overflow-auto text-12px">
      <div
        v-for="(x, i) in items"
        :key="i"
        class="border-b border-gray-100 py-6px dark:border-gray-700"
      >
        <div class="flex cursor-pointer items-start gap-8px" @click="openIdx = openIdx === i ? null : i">
          <span class="w-60px shrink-0 font-mono text-11px text-gray-400">{{ hhmmss(x.ts) }}</span>
          <span class="w-170px shrink-0 truncate">{{ x.type }}</span>
          <div class="min-w-0 flex-1">
            <span
              class="cursor-pointer border-b border-dashed border-gray-300 font-mono"
              title="点一下显示完整 ID"
              @click.stop="toggleFull(i)"
            >{{ showFull[i] ? (x.user_full || x.user || '—') : (x.user || mask(x.user_full)) }}</span>
            <span v-if="x.content || x.button_data" class="text-gray-500">
              · {{ [x.content, x.button_data].filter(Boolean).join(' · ') }}
            </span>
            <div class="mt-2px font-mono text-10px text-gray-400">
              <span v-if="x.event_id">event {{ x.event_id }}</span>
              <span v-if="x.msg_id" class="ml-8px">msg {{ x.msg_id }}</span>
            </div>
          </div>
        </div>
        <pre
          v-if="openIdx === i"
          class="mt-6px overflow-auto rd-4px bg-gray-50 p-10px text-11px dark:bg-gray-800"
        >{{ JSON.stringify(x, null, 2) }}</pre>
      </div>
    </div>
  </NCard>
</template>
