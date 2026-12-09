<script setup lang="ts">
import { computed } from 'vue'
import DOMPurify from 'dompurify'
import MarkdownIt from 'markdown-it'
import type { UiMessage } from '../stores/chat'

const props = defineProps<{ message: UiMessage }>()

const md = new MarkdownIt({ html: false, linkify: true, breaks: true })

const isUser = computed(() => props.message.role === 'user')

// 学生消息一律纯文本，助手消息渲染 markdown 后消毒（前端是 XSS 的最后一道防线）
const rendered = computed(() => {
  if (isUser.value) return ''
  return DOMPurify.sanitize(md.render(props.message.content || ''))
})
</script>

<template>
  <div class="msg" :class="{ user: isUser }">
    <div v-if="!isUser" class="avatar" aria-hidden="true">
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none">
        <rect x="3" y="5" width="18" height="14" rx="4" stroke="currentColor" stroke-width="2" />
        <circle cx="9" cy="12" r="1.4" fill="currentColor" />
        <circle cx="15" cy="12" r="1.4" fill="currentColor" />
      </svg>
    </div>

    <div class="bubble">
      <span v-if="message.pending && !message.content" class="typing">
        <span></span><span></span><span></span>
      </span>
      <template v-else-if="isUser">{{ message.content }}</template>
      <span v-else v-html="rendered"></span>
    </div>
  </div>
</template>
