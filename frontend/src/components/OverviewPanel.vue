<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { store } from '../stores/chat'
import { deleteMyData, loadOverview } from '../composables/useChat'
import { exportMeUrl } from '../api/client'

const deleting = ref(false)

onMounted(() => {
  void loadOverview()
})

function shortDate(iso: string): string {
  return new Date(iso).toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' })
}

async function removeMyData(): Promise<void> {
  const ok = window.confirm(
    '确定删除你的全部数据吗？包括所有对话记录、学习画像。删除后无法恢复。',
  )
  if (!ok) return
  deleting.value = true
  await deleteMyData()
  deleting.value = false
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

      <section class="my-data">
        <h3 class="overview-sub">我的数据</h3>
        <p class="my-data-hint">
          导出会下载你在这台设备上的全部对话记录；删除会清除你的所有数据，无法恢复。
        </p>
        <div class="my-data-actions">
          <a class="ghost-btn" :href="exportMeUrl" download="my-data.json">导出我的数据</a>
          <button class="danger-btn" :disabled="deleting" @click="removeMyData">
            {{ deleting ? '删除中…' : '删除我的全部数据' }}
          </button>
        </div>
      </section>
    </section>
  </div>
</template>
