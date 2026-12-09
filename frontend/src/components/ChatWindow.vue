<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import { store } from '../stores/chat'
import MessageBubble from './MessageBubble.vue'

const scroller = ref<HTMLElement | null>(null)

function scrollToBottom(smooth = false) {
  const el = scroller.value
  if (!el) return
  el.scrollTo({ top: el.scrollHeight, behavior: smooth ? 'smooth' : 'auto' })
}

watch(
  () => [store.messages.length, store.messages.at(-1)?.content],
  async () => {
    await nextTick()
    scrollToBottom()
  },
)

const welcome = '我是你的学习助手，有任何学习问题可以向我求助哦~'
</script>

<template>
  <div ref="scroller" class="chat-scroll">
    <div class="chat-column">
      <MessageBubble
        v-if="store.messages.length === 0"
        :message="{
          id: 0,
          role: 'assistant',
          content: welcome,
          agent: null,
          created_at: '',
        }"
      />
      <MessageBubble v-for="m in store.messages" :key="m.id" :message="m" />
    </div>
  </div>
</template>
