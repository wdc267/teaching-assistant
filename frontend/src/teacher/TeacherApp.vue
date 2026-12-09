<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  TeacherError,
  teacherApi,
  type TeacherMessage,
  type TeacherSessionDetail,
  type TeacherStudentDetail,
  type TeacherStudentRow,
} from './api'

type Status = 'loading' | 'login' | 'disabled' | 'ready'

const status = ref<Status>('loading')
const password = ref('')
const loginError = ref('')
const busy = ref(false)

const students = ref<TeacherStudentRow[]>([])
const filter = ref('')
const selectedId = ref<number | null>(null)
const detail = ref<TeacherStudentDetail | null>(null)
const detailLoading = ref(false)
const openSession = ref<TeacherSessionDetail | null>(null)
const sessionLoading = ref(false)
const toast = ref('')

const STATE_LABEL: Record<string, string> = {
  guide: '引导',
  strategy: '策略',
  encourage: '鼓励',
}

const filtered = computed(() => {
  const q = filter.value.trim()
  if (!q) return students.value
  return students.value.filter((s) => s.name.includes(q))
})

function flash(msg: string) {
  toast.value = msg
  setTimeout(() => {
    if (toast.value === msg) toast.value = ''
  }, 2600)
}

async function boot() {
  try {
    await teacherApi.me()
    status.value = 'ready'
    await loadStudents()
  } catch (e) {
    if (e instanceof TeacherError && e.status === 503) status.value = 'disabled'
    else if (e instanceof TeacherError && e.status === 401) status.value = 'login'
    else status.value = 'login'
  }
}

async function submitLogin() {
  if (!password.value || busy.value) return
  busy.value = true
  loginError.value = ''
  try {
    await teacherApi.login(password.value)
    password.value = ''
    status.value = 'ready'
    await loadStudents()
  } catch (e) {
    if (e instanceof TeacherError && e.status === 503) {
      status.value = 'disabled'
    } else if (e instanceof TeacherError && e.status === 401) {
      loginError.value = '口令不正确'
    } else {
      loginError.value = '登录失败，请稍后重试'
    }
  } finally {
    busy.value = false
  }
}

async function logout() {
  try {
    await teacherApi.logout()
  } catch {
    /* 忽略 */
  }
  status.value = 'login'
  students.value = []
  detail.value = null
  selectedId.value = null
  openSession.value = null
}

async function loadStudents() {
  try {
    const res = await teacherApi.students()
    students.value = res.items
  } catch (e) {
    if (e instanceof TeacherError && e.status === 401) status.value = 'login'
    else flash('学生列表加载失败')
  }
}

async function selectStudent(id: number) {
  selectedId.value = id
  openSession.value = null
  detailLoading.value = true
  try {
    detail.value = await teacherApi.student(id)
  } catch {
    flash('学生详情加载失败')
    detail.value = null
  } finally {
    detailLoading.value = false
  }
}

async function openSessionDetail(id: number) {
  sessionLoading.value = true
  openSession.value = null
  try {
    openSession.value = await teacherApi.session(id)
  } catch {
    flash('会话详情加载失败')
  } finally {
    sessionLoading.value = false
  }
}

async function removeSession(row: { id: number; title: string }) {
  const ok = window.confirm(`永久清除会话「${row.title}」？\n\n消息将从数据库中删除，无法恢复。`)
  if (!ok) return
  try {
    await teacherApi.deleteSession(row.id)
    flash('会话已清除')
    if (openSession.value?.session.id === row.id) openSession.value = null
    if (selectedId.value !== null) await selectStudent(selectedId.value)
  } catch {
    flash('清除失败')
  }
}

async function removeStudent(s: { student_id: number; name: string }) {
  const ok = window.confirm(
    `永久删除学生「${s.name}」的全部数据？\n\n该生所有会话与消息都会被清除，无法恢复。`,
  )
  if (!ok) return
  try {
    await teacherApi.deleteStudent(s.student_id)
    flash('学生数据已清除')
    detail.value = null
    selectedId.value = null
    openSession.value = null
    await loadStudents()
  } catch {
    flash('删除失败')
  }
}

function download(anonymize: boolean) {
  // 用 a 标签而不是 fetch：浏览器会带上 cookie 并直接走下载
  const a = document.createElement('a')
  a.href = teacherApi.exportUrl(anonymize)
  a.download = anonymize ? 'students-anonymized.csv' : 'students.csv'
  document.body.appendChild(a)
  a.click()
  a.remove()
}

function fmt(iso: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(
    d.getMinutes(),
  ).padStart(2, '0')}`
}

function roleLabel(m: TeacherMessage): string {
  if (m.role === 'user') return '学生'
  return m.agent ? `助手·${m.agent}` : '助手'
}

onMounted(() => {
  void boot()
})
</script>

<template>
  <div class="t-shell">
    <header class="t-topbar">
      <strong class="t-brand">教师管理后台</strong>
      <span class="t-sub">班级学习情况与数据管理</span>
      <div class="t-spacer"></div>
      <template v-if="status === 'ready'">
        <button class="t-btn ghost" @click="download(true)">导出（脱敏）</button>
        <button class="t-btn ghost" @click="download(false)">导出 CSV</button>
        <button class="t-btn ghost" @click="loadStudents">刷新</button>
        <button class="t-btn ghost" @click="logout">退出</button>
      </template>
    </header>

    <!-- 未配置口令 -->
    <div v-if="status === 'disabled'" class="t-center">
      <div class="t-card narrow">
        <h2>教师端未启用</h2>
        <p>
          服务端未配置 <code>TEACHER_PASSWORD</code>。在 <code>.env</code> 中设置后重启服务即可使用。
        </p>
      </div>
    </div>

    <!-- 登录 -->
    <div v-else-if="status === 'login'" class="t-center">
      <form class="t-card narrow" @submit.prevent="submitLogin">
        <h2>教师登录</h2>
        <p>输入教师口令进入管理后台。学生账号无法访问此页面。</p>
        <input
          v-model="password"
          type="password"
          placeholder="教师口令"
          autocomplete="current-password"
          aria-label="教师口令"
        />
        <button class="t-btn primary" type="submit" :disabled="!password || busy">进入</button>
        <p v-if="loginError" class="t-error">{{ loginError }}</p>
      </form>
    </div>

    <div v-else-if="status === 'loading'" class="t-center">
      <p class="t-muted">正在加载…</p>
    </div>

    <!-- 主界面 -->
    <main v-else class="t-main">
      <aside class="t-students">
        <input v-model="filter" class="t-search" placeholder="搜索姓名…" aria-label="搜索学生" />
        <p v-if="filtered.length === 0" class="t-muted t-pad">暂无学生</p>
        <button
          v-for="s in filtered"
          :key="s.student_id"
          class="t-student"
          :class="{ active: s.student_id === selectedId }"
          @click="selectStudent(s.student_id)"
        >
          <span class="t-student-name">{{ s.name }}</span>
          <span class="t-student-meta">
            {{ s.turn_count }} 轮 · {{ s.task_count }} 题
            <span v-if="s.state" class="t-state" :data-state="s.state">
              {{ STATE_LABEL[s.state] || s.state }}
            </span>
          </span>
          <span class="t-student-time">{{ fmt(s.last_active_at || s.last_seen_at) }}</span>
        </button>
      </aside>

      <section class="t-detail">
        <p v-if="!selectedId" class="t-muted t-pad">从左侧选择一名学生查看学习情况。</p>
        <p v-else-if="detailLoading" class="t-muted t-pad">加载中…</p>

        <template v-else-if="detail">
          <div class="t-detail-head">
            <div>
              <h2>{{ detail.student.name }}</h2>
              <p class="t-muted">
                首次进入 {{ fmt(detail.student.created_at) }} · 最近活跃
                {{ fmt(detail.student.last_seen_at) }}
              </p>
            </div>
            <button class="t-btn danger" @click="removeStudent(detail.student)">删除该生数据</button>
          </div>

          <div class="t-stats">
            <div class="t-stat"><b>{{ detail.stats.turn_count }}</b><span>提问轮次</span></div>
            <div class="t-stat"><b>{{ detail.stats.task_count }}</b><span>练习题目</span></div>
            <div class="t-stat"><b>{{ detail.stats.session_count }}</b><span>有效会话</span></div>
            <div class="t-stat"><b>{{ detail.stats.deleted_session_count }}</b><span>学生删除</span></div>
          </div>

          <h3 class="t-section">会话</h3>
          <p v-if="detail.sessions.length === 0" class="t-muted">该生还没有会话。</p>
          <table v-else class="t-table">
            <thead>
              <tr>
                <th>标题</th>
                <th>状态</th>
                <th>错/对</th>
                <th>题目</th>
                <th>消息</th>
                <th>更新</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="s in detail.sessions"
                :key="s.id"
                :class="{ 't-row-deleted': s.deleted_at }"
              >
                <td class="t-ellipsis" :title="s.title">{{ s.title }}</td>
                <td>
                  <span class="t-state" :data-state="s.state">
                    {{ STATE_LABEL[s.state] || s.state }}
                  </span>
                </td>
                <td class="t-num">{{ s.wrong_streak }} / {{ s.correct_streak }}</td>
                <td class="t-ellipsis" :title="s.task || ''">{{ s.task || '—' }}</td>
                <td class="t-num">{{ s.message_count }}</td>
                <td class="t-num">{{ fmt(s.updated_at) }}</td>
                <td class="t-actions">
                  <button class="t-link" @click="openSessionDetail(s.id)">查看</button>
                  <button class="t-link danger" @click="removeSession(s)">清除</button>
                </td>
              </tr>
            </tbody>
          </table>
        </template>
      </section>
    </main>

    <!-- 会话详情抽屉 -->
    <div v-if="sessionLoading || openSession" class="t-drawer-mask" @click.self="openSession = null">
      <div class="t-drawer">
        <div class="t-drawer-head">
          <h3>{{ openSession?.session.title || '加载中…' }}</h3>
          <button class="t-btn ghost" @click="openSession = null">关闭</button>
        </div>
        <p v-if="sessionLoading" class="t-muted t-pad">加载中…</p>
        <template v-else-if="openSession">
          <div class="t-drawer-meta">
            <span>学生：{{ openSession.session.student_name }}</span>
            <span>状态：
              <span class="t-state" :data-state="openSession.session.state">
                {{ STATE_LABEL[openSession.session.state] || openSession.session.state }}
              </span>
            </span>
            <span>错/对：{{ openSession.session.wrong_streak }} / {{ openSession.session.correct_streak }}</span>
            <span v-if="openSession.session.deleted_at" class="t-tag">学生已删除</span>
          </div>
          <p v-if="openSession.session.summary" class="t-summary">
            <b>摘要</b>{{ openSession.session.summary }}
          </p>

          <ul class="t-msg-list">
            <li v-for="m in openSession.messages" :key="m.id" :class="['t-msg', m.role]">
              <div class="t-msg-head">
                <b>{{ roleLabel(m) }}</b>
                <span class="t-muted">{{ fmt(m.created_at) }}</span>
                <span v-if="m.guard_hit" class="t-tag warn">护栏命中</span>
              </div>
              <p class="t-msg-body">{{ m.content }}</p>
              <div class="t-msg-trace">
                <span v-if="m.intent">intent={{ m.intent }}</span>
                <span v-if="m.verdict">verdict={{ m.verdict }}</span>
                <span v-if="m.confidence !== null">conf={{ m.confidence?.toFixed(2) }}</span>
                <span v-if="m.state_before || m.state_after">
                  state {{ m.state_before || '—' }} → {{ m.state_after || '—' }}
                </span>
                <span v-if="m.core_confusion">卡点：{{ m.core_confusion }}</span>
                <span v-if="m.latency_ms !== null">{{ m.latency_ms }}ms</span>
              </div>
            </li>
          </ul>
        </template>
      </div>
    </div>

    <div v-if="toast" class="t-toast">{{ toast }}</div>
  </div>
</template>
