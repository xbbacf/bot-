<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { NButton, NCard, NInput, NRadioButton, NRadioGroup, NSelect, NTag, NInputNumber } from 'naive-ui';
import { qb } from '@/service/qqbot';

defineOptions({ name: 'Send' });

const kind = ref<'c2c' | 'group'>('c2c');
const target = ref('');
const text = ref('');
const mode = ref<string>('active');
const reason = ref('');
const output = ref('');
const outputOk = ref(true);
const busy = ref(false);
const writeEnabled = ref(false);

const kindOptions = [
  { label: '单聊（c2c）', value: 'c2c' },
  { label: '群聊（group）', value: 'group' }
];

async function init() {
  try {
    const me = await qb.me();
    writeEnabled.value = Boolean(me.write_enabled);
  } catch {
    writeEnabled.value = false;
  }
}
onMounted(init);

async function doSend(dry: boolean) {
  busy.value = true;
  output.value = '请求中…';
  outputOk.value = true;
  try {
    const r = await qb.send({
      kind: kind.value,
      target: target.value.trim(),
      text: text.value,
      mode: mode.value,
      reason: reason.value.trim(),
      dry_run: dry
    });
    output.value = JSON.stringify(r, null, 2);
    outputOk.value = Boolean(r.ok);
  } catch (e: any) {
    output.value = e?.message || '发送失败';
    outputOk.value = false;
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <NCard size="small" title="发消息">
    <template #header-extra>
      <NTag :type="writeEnabled ? 'warning' : 'default'" size="small">
        {{ writeEnabled ? '写操作开启' : '写操作关闭（只读）' }}
      </NTag>
    </template>

    <div class="max-w-600px">
      <div class="mb-12px">
        <div class="mb-4px text-12px text-gray-500">目标类型</div>
        <NSelect v-model:value="kind" :options="kindOptions" size="small" />
      </div>

      <div class="mb-12px">
        <div class="mb-4px text-12px text-gray-500">OpenID（单聊填用户，群聊填群 ID）</div>
        <NInput v-model:value="target" size="small" placeholder="从事件页点开完整 ID 复制" />
      </div>

      <div class="mb-12px">
        <div class="mb-4px text-12px text-gray-500">内容</div>
        <NInput v-model:value="text" type="textarea" :rows="4" placeholder="要发的内容" />
      </div>

      <div class="mb-12px flex gap-12px">
        <div class="flex-1">
          <div class="mb-4px text-12px text-gray-500">消息模式</div>
          <NRadioGroup v-model:value="mode" size="small">
            <NRadioButton value="active">主动</NRadioButton>
            <NRadioButton value="passive">被动</NRadioButton>
          </NRadioGroup>
        </div>
        <div class="flex-1">
          <div class="mb-4px text-12px text-gray-500">原因（写审计）</div>
          <NInput v-model:value="reason" size="small" placeholder="例如：回复用户反馈" />
        </div>
      </div>

      <div class="flex gap-8px">
        <NButton size="small" :loading="busy" :disabled="!writeEnabled" @click="doSend(true)">预检</NButton>
        <NButton type="primary" size="small" :loading="busy" :disabled="!writeEnabled" @click="doSend(false)">
          发送
        </NButton>
      </div>

      <pre
        v-if="output"
        class="mt-12px max-h-40vh overflow-auto rd-6px p-10px text-11px"
        :class="outputOk ? 'bg-gray-50 dark:bg-gray-800' : 'bg-red-50 text-red-600'"
      >{{ output }}</pre>
    </div>
  </NCard>
</template>
