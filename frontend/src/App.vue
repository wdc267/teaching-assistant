<script setup lang="ts">
import { onMounted } from 'vue'
import { store } from './stores/chat'
import { bootstrap, newSession } from './composables/useChat'
import ChatWindow from './components/ChatWindow.vue'
import Composer from './components/Composer.vue'
import SessionDrawer from './components/SessionDrawer.vue'
import NameGate from './components/NameGate.vue'
import OverviewPanel from './components/OverviewPanel.vue'

onMounted(() => {
  void bootstrap()
})
</script>

<template>
  <div class="app-shell">
    <SessionDrawer v-if="store.student" />

    <div class="main">
      <header class="topbar">
        <button
          v-if="store.student"
          class="ghost-btn"
          aria-label="历史会话"
          @click="store.drawerOpen = !store.drawerOpen"
        >
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none">
            <path d="M4 6h16M4 12h16M4 18h10" stroke="currentColor" stroke-width="2" stroke-linecap="round" />
          </svg>
        </button>

        <div class="brand-mark">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none">
            <rect x="3" y="5" width="18" height="14" rx="4" stroke="currentColor" stroke-width="2" />
            <circle cx="9" cy="12" r="1.6" fill="currentColor" />
            <circle cx="15" cy="12" r="1.6" fill="currentColor" />
          </svg>
        </div>
        <div class="brand-text">
          <h1>学习小助手</h1>
          <p>随时为你解答学习疑问</p>
        </div>

        <div class="topbar-spacer"></div>

        <button
          v-if="store.student"
          class="ghost-btn"
          aria-label="我的学习情况"
          @click="store.overviewOpen = true"
        >
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none">
            <circle cx="12" cy="9" r="3.5" stroke="currentColor" stroke-width="2" />
            <path
              d="M5 20a7 7 0 0 1 14 0"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
            />
          </svg>
          我的学习情况
        </button>

        <button v-if="store.student" class="ghost-btn" @click="newSession">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none">
            <path
              d="M20 12a8 8 0 1 1-2.34-5.66M20 4v4h-4"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
          </svg>
          新对话
        </button>
      </header>

      <NameGate v-if="!store.student" />
      <template v-else>
        <ChatWindow />
        <Composer />
      </template>
    </div>

    <OverviewPanel v-if="store.student && store.overviewOpen" />

    <div v-if="store.error && store.student" class="error-toast">{{ store.error }}</div>
  </div>
</template>
