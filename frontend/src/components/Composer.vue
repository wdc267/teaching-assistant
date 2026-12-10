<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { store } from '../stores/chat'
import { sendMessage } from '../composables/useChat'

const text = ref('')
const box = ref<HTMLTextAreaElement | null>(null)

const canSend = computed(() => text.value.trim().length > 0 && !store.streaming)

function autoGrow() {
  const el = box.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, 132) + 'px'
}

async function submit() {
  if (!canSend.value) return
  const content = text.value
  text.value = ''
  await nextTick()
  autoGrow()
  const sent = await sendMessage(content)
  // 被本地拦下（如超过 4000 字）时把原文放回去，否则内容被清空还没发出去
  if (!sent) {
    text.value = content
    await nextTick()
    autoGrow()
  }
}

function onKeydown(e: KeyboardEvent) {
  // Enter 发送，Shift+Enter 换行
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    void submit()
  }
}
</script>

<template>
  <div class="composer-wrap">
    <div class="composer">
      <textarea
        ref="box"
        v-model="text"
        rows="1"
        placeholder="输入你的问题..."
        aria-label="输入你的问题"
        @input="autoGrow"
        @keydown="onKeydown"
      ></textarea>
      <button class="send-btn" :disabled="!canSend" aria-label="发送" @click="submit">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none">
          <path
            d="M4 12l16-8-6 16-3.2-6.4L4 12z"
            stroke="currentColor"
            stroke-width="2"
            stroke-linejoin="round"
            stroke-linecap="round"
          />
        </svg>
      </button>
    </div>
  </div>
</template>
