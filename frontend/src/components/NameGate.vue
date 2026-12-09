<script setup lang="ts">
import { computed, ref } from 'vue'
import { store } from '../stores/chat'
import { login } from '../composables/useChat'

const name = ref('')
const busy = ref(false)
const canSubmit = computed(() => name.value.trim().length > 0 && !busy.value)

async function submit() {
  if (!canSubmit.value) return
  busy.value = true
  // 允许输入 "张三" 或 "姓名张三"，后端统一归一化
  const ok = await login(name.value.trim())
  busy.value = false
  if (ok) name.value = ''
}
</script>

<template>
  <div class="name-gate">
    <form class="name-card" @submit.prevent="submit">
      <div class="brand-mark" style="margin: 0 auto">
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none">
          <rect x="3" y="5" width="18" height="14" rx="4" stroke="currentColor" stroke-width="2" />
          <circle cx="9" cy="12" r="1.6" fill="currentColor" />
          <circle cx="15" cy="12" r="1.6" fill="currentColor" />
        </svg>
      </div>
      <h2>学习小助手</h2>
      <p>
        我是你的学习助手，有任何学习问题可以向我求助哦~<br />
        开始前请先输入你的姓名，格式为：<strong>姓名xxx</strong>
      </p>
      <input
        v-model="name"
        placeholder="姓名张三"
        maxlength="20"
        aria-label="输入你的姓名"
        autocomplete="off"
      />
      <button type="submit" :disabled="!canSubmit">开始学习</button>
      <p v-if="store.error" style="color: #d14343; margin-top: 10px; font-size: 13px">
        {{ store.error }}
      </p>
    </form>
  </div>
</template>
