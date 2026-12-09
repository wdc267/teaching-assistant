<script setup lang="ts">
import { computed } from 'vue'
import type { SessionSummary } from '../api/client'
import { store } from '../stores/chat'
import { newSession, switchSession } from '../composables/useChat'

const groups = computed(() => {
  const today: SessionSummary[] = []
  const yesterday: SessionSummary[] = []
  const thisWeek: SessionSummary[] = []
  const earlier: SessionSummary[] = []

  const now = new Date()
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const day = 86_400_000

  for (const s of store.sessions) {
    const t = new Date(s.updated_at).getTime()
    if (t >= startOfToday) today.push(s)
    else if (t >= startOfToday - day) yesterday.push(s)
    else if (t >= startOfToday - 7 * day) thisWeek.push(s)
    else earlier.push(s)
  }
  return [
    { label: '今天', items: today },
    { label: '昨天', items: yesterday },
    { label: '本周', items: thisWeek },
    { label: '更早', items: earlier },
  ].filter((g) => g.items.length > 0)
})

function relative(iso: string): string {
  const t = new Date(iso).getTime()
  const diffMin = Math.floor((Date.now() - t) / 60_000)
  if (diffMin < 1) return '刚刚'
  if (diffMin < 60) return `${diffMin} 分钟前`
  const diffH = Math.floor(diffMin / 60)
  if (diffH < 24) return `${diffH} 小时前`
  return new Date(iso).toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' })
}
</script>

<template>
  <aside class="sidebar" :class="{ open: store.drawerOpen }">
    <div class="sidebar-inner">
      <button class="new-chat-btn" @click="newSession">+ 新对话</button>

      <div class="session-list">
        <p v-if="store.sessions.length === 0" class="sidebar-empty">
          还没有历史对话。<br />输入姓名后就可以开始提问了。
        </p>
        <template v-for="group in groups" :key="group.label">
          <div class="session-group-label">{{ group.label }}</div>
          <button
            v-for="s in group.items"
            :key="s.id"
            class="session-item"
            :class="{ active: s.id === store.activeSessionId }"
            :title="s.title"
            @click="switchSession(s.id)"
          >
            {{ s.title }}
            <span class="sr-only">{{ relative(s.updated_at) }}</span>
          </button>
        </template>
      </div>
    </div>
  </aside>
</template>
