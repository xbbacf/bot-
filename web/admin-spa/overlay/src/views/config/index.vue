<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { NCard } from 'naive-ui';
import { qb } from '@/service/qqbot';

defineOptions({ name: 'Config' });

const c = ref<any>({});
const err = ref('');

const main = computed(() => [
  ['运行模式', c.value.mode],
  ['沙箱', c.value.sandbox ? '是' : '否'],
  ['API 地址', c.value.api_base],
  ['Webhook 路径', c.value.webhook_path],
  ['验签', c.value.verify_webhook ? '开启' : '关闭'],
  ['后台 ACK', c.value.webhook_background ? '开启' : '关闭'],
  ['签名容差', `${c.value.signature_tolerance ?? '—'} 秒`],
  ['Redis', c.value.redis_enabled ? '启用' : '未启用'],
  ['写操作', c.value.write_enabled ? '开启' : '只读']
]);

const limits = computed(() => {
  const l = c.value.limits || {};
  return [
    ['机器人全局 QPM', l.bot_qpm],
    ['单目标 QPM', l.target_qpm],
    ['单事件最大回复', l.max_reply_per_event],
    ['会话 TTL', `${l.session_ttl ?? '—'} 秒`],
    ['日志条数', c.value.log_size]
  ];
});

onMounted(async () => {
  try {
    c.value = await qb.config();
  } catch (e: any) {
    err.value = e?.message || '加载失败';
  }
});
</script>

<template>
  <div>
    <div v-if="err" class="mb-12px rd-6px bg-red-50 px-12px py-8px text-13px text-red-600">{{ err }}</div>

    <div class="grid grid-cols-1 gap-12px xl:grid-cols-2">
      <NCard size="small" title="运行参数">
        <div
          v-for="[k, v] in main"
          :key="k"
          class="flex justify-between border-b border-gray-100 py-7px text-12px last:border-0 dark:border-gray-700"
        >
          <span class="text-gray-500">{{ k }}</span>
          <span class="ml-12px break-all text-right font-mono text-gray-700 dark:text-gray-200">{{ v ?? '—' }}</span>
        </div>
      </NCard>

      <NCard size="small" title="限流与容量">
        <div
          v-for="[k, v] in limits"
          :key="k"
          class="flex justify-between border-b border-gray-100 py-7px text-12px last:border-0 dark:border-gray-700"
        >
          <span class="text-gray-500">{{ k }}</span>
          <span class="font-mono text-gray-700 dark:text-gray-200">{{ v ?? '—' }}</span>
        </div>
      </NCard>
    </div>

    <NCard v-if="c.note" size="small" title="说明" class="mt-12px">
      <p class="text-12px text-gray-500">{{ c.note }}</p>
    </NCard>
  </div>
</template>
