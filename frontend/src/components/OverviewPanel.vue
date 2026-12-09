<script setup lang="ts">
import { onMounted } from 'vue'
import { store } from '../stores/chat'
import { loadOverview } from '../composables/useChat'

onMounted(() => {
  void loadOverview()
})

function shortDate(iso: string): string {
  return new Date(iso).toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' })
}
</script>

<template>
  <div class="overview-backdrop" @click.self="store.overviewOpen = false">
    <section class="overview-card" role="dialog" aria-label="我的学习情况">
      <header class="overview-head">
        <h2>我的学习情况</h2>
        <button class="ghost-btn" aria-label="关闭" @click="store.overviewOpen = false">✕</button>
      </header>

      <p v-if="!store.overview" class="overview-empty">正在加载…</p>

      <template v-else>
        <div class="stat-grid">
          <div class="stat-tile">
            <span class="stat-value">{{ store.overview.turn_count }}</span>
            <span class="stat-label">提问次数</span>
          </div>
          <div class="stat-tile">
            <span class="stat-value">{{ store.overview.task_count }}</span>
            <span class="stat-label">练习题目</span>
          </div>
          <div class="stat-tile">
            <span class="stat-value">{{ store.overview.active_days }}</span>
            <span class="stat-label">学习天数</span>
          </div>
          <div class="stat-tile">
            <span class="stat-value">{{ store.overview.session_count }}</span>
            <span class="stat-label">对话数</span>
          </div>
        </div>

        <h3 class="overview-sub">最近练习</h3>
        <ul v-if="store.overview.recent_tasks.length > 0" class="task-list">
          <li v-for="t in store.overview.recent_tasks" :key="t.task">
            <span class="task-name">{{ t.task }}</span>
            <span class="task-date">{{ shortDate(t.last_at) }}</span>
          </li>
        </ul>
        <p v-else class="overview-empty">还没有完成过的题目，先从一个问题开始吧。</p>
      </template>
    </section>
  </div>
</template>
