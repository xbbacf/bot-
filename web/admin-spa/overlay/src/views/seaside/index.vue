<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { NCard, NGrid, NGi } from 'naive-ui';
import { qb } from '@/service/qqbot';

defineOptions({ name: 'Seaside' });

const s = ref<any>({});
const err = ref('');
const loading = ref(true);

const bottles = computed(() => [
  { name: '在海里', n: s.value.bottles?.floating ?? 0 },
  { name: '等潮', n: s.value.bottles?.waiting ?? 0 },
  { name: '封着', n: s.value.bottles?.sealed ?? 0 },
  { name: '已海葬', n: s.value.bottles?.buried ?? 0 }
]);
const maxBottle = computed(() => Math.max(1, ...bottles.value.map(x => x.n)));

const rel = computed(() => [
  ['今天来过', s.value.active_today],
  ['牵绊 · 待同意', s.value.bonds?.pending],
  ['牵绊 · 解除中', s.value.bonds?.dissolving],
  ['墙上/祝愿', s.value.walls],
  ['胶囊待开启', s.value.capsules_pending],
  ['灯塔（今日）', s.value.lamps_today],
  ['待领事件', s.value.inbox_pending]
]);
const state = computed(() => s.value.state || {});

async function load() {
  try {
    s.value = await qb.seaside();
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
  <div>
    <div v-if="err" class="mb-12px rd-6px bg-red-50 px-12px py-8px text-13px text-red-600">{{ err }}</div>

    <NCard v-if="s.ok === false" size="small">
      <div class="text-13px text-orange-500">海边数据库未就绪：{{ s.reason || '读取失败' }}</div>
    </NCard>

    <template v-else>
      <NGrid :x-gap="12" :y-gap="12" cols="2 s:2 m:4" responsive="screen">
        <NGi>
          <NCard size="small">
            <div class="text-12px text-gray-500">名片</div>
            <div class="mt-4px text-24px font-600">{{ s.accounts ?? 0 }}</div>
            <div class="mt-2px text-11px text-gray-400">注册过的平台 ID</div>
          </NCard>
        </NGi>
        <NGi>
          <NCard size="small">
            <div class="text-12px text-gray-500">瓶子</div>
            <div class="mt-4px text-24px font-600">{{ s.bottles?.total ?? 0 }}</div>
            <div class="mt-2px text-11px text-gray-400">投出去的全部</div>
          </NCard>
        </NGi>
        <NGi>
          <NCard size="small">
            <div class="text-12px text-gray-500">活跃牵绊</div>
            <div class="mt-4px text-24px font-600 text-green-600">{{ s.bonds?.active ?? 0 }}</div>
            <div class="mt-2px text-11px text-gray-400">已成立</div>
          </NCard>
        </NGi>
        <NGi>
          <NCard size="small">
            <div class="text-12px text-gray-500">待回音</div>
            <div class="mt-4px text-24px font-600" :class="s.echoes_unread ? 'text-orange-500' : ''">
              {{ s.echoes_unread ?? 0 }}
            </div>
            <div class="mt-2px text-11px text-gray-400">别人回了还没看</div>
          </NCard>
        </NGi>
      </NGrid>

      <div class="mt-12px grid grid-cols-1 gap-12px xl:grid-cols-3">
        <NCard size="small" title="瓶子分布">
          <div v-for="b in bottles" :key="b.name" class="mb-8px">
            <div class="mb-2px flex justify-between text-12px">
              <span class="text-gray-600 dark:text-gray-300">{{ b.name }}</span>
              <span class="text-gray-500">{{ b.n }}</span>
            </div>
            <div class="h-6px overflow-hidden rd-full bg-gray-100 dark:bg-gray-700">
              <div class="h-full rd-full bg-primary" :style="{ width: `${Math.max(2, (b.n / maxBottle) * 100)}%` }" />
            </div>
          </div>
        </NCard>

        <NCard size="small" title="关系与记忆">
          <div v-for="[k, v] in rel" :key="k" class="flex justify-between border-b border-gray-100 py-6px text-12px last:border-0 dark:border-gray-700">
            <span class="text-gray-500">{{ k }}</span>
            <span class="font-mono text-gray-700 dark:text-gray-200">{{ v ?? '—' }}</span>
          </div>
        </NCard>

        <NCard size="small" title="海况 · 时空">
          <div class="flex justify-between border-b border-gray-100 py-6px text-12px dark:border-gray-700">
            <span class="text-gray-500">海况</span><span class="text-gray-700 dark:text-gray-200">{{ state.line || '—' }}</span>
          </div>
          <div class="flex justify-between border-b border-gray-100 py-6px text-12px dark:border-gray-700">
            <span class="text-gray-500">月相</span><span class="text-gray-700 dark:text-gray-200">{{ state.moon || '—' }}</span>
          </div>
          <div class="flex justify-between border-b border-gray-100 py-6px text-12px dark:border-gray-700">
            <span class="text-gray-500">雾夜</span><span class="text-gray-700 dark:text-gray-200">{{ state.deep_night ? '是' : '否' }}</span>
          </div>
          <div class="flex justify-between py-6px text-12px">
            <span class="text-gray-500">下一次潮</span>
            <span class="text-gray-700 dark:text-gray-200">{{
              state.next_tide ? new Date(state.next_tide * 1000).toLocaleString('zh-CN', { hour12: false }) : '—'
            }}</span>
          </div>
        </NCard>
      </div>
    </template>
  </div>
</template>
