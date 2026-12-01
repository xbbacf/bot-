<script setup lang="ts">
import { ref } from 'vue';
import { NCard, NInput, NButton } from 'naive-ui';
import { fetchLoginPassword } from '@/service/qqbot-auth';
import { useAuthStore } from '@/store/modules/auth';

defineOptions({ name: 'Login' });

const authStore = useAuthStore();
const password = ref('');
const err = ref('');
const busy = ref(false);

async function handleLogin() {
  err.value = '';
  if (!password.value) {
    err.value = '请输入管理密码';
    return;
  }

  busy.value = true;
  try {
    const check = await fetchLoginPassword(password.value);
    if (!check.ok) {
      err.value = check.message || '密码不正确';
      return;
    }
    await authStore.login('admin', password.value, true);
    if (!authStore.isLogin) {
      err.value = '登录没有生效，请刷新页面重试';
    }
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="size-full flex-col-center bg-#f5f7fa dark:bg-#101014">
    <NCard class="w-380px <sm:w-320px" :bordered="false">
      <div class="mb-20px text-center">
        <div class="text-28px">🌊</div>
        <h2 class="mt-8px text-20px font-600">海边 · 控制台</h2>
        <p class="mt-4px text-12px text-gray-500">QQ 机器人运行监控（只读为主）</p>
      </div>

      <NInput
        v-model:value="password"
        type="password"
        show-password-on="click"
        placeholder="管理密码"
        size="large"
        :status="err ? 'error' : undefined"
        @keyup.enter="handleLogin"
      />

      <p v-if="err" class="mt-8px text-12px text-red-500">{{ err }}</p>

      <NButton class="mt-16px" type="primary" size="large" block :loading="busy" @click="handleLogin">
        登 录
      </NButton>

      <p class="mt-16px text-center text-11px text-gray-400">密码保存在服务器 .env 的 ADMIN_PASSWORD</p>
    </NCard>
  </div>
</template>

<style scoped></style>
