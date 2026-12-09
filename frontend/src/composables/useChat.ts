import { api, streamMessage, ApiError } from '../api/client'
import { nextLocalId, resetChat, store } from '../stores/chat'

let controller: AbortController | null = null

export async function bootstrap(): Promise<void> {
  try {
    store.student = await api.me()
    if (store.student.active_session_id) {
      await switchSession(store.student.active_session_id)
    }
    await loadSessions()
  } catch (e) {
    if (e instanceof ApiError && e.status === 401) {
      store.student = null
    }
  }
}

export async function login(name: string): Promise<boolean> {
  store.error = ''
  try {
    store.student = await api.lookup(name)
    await loadSessions()
    if (store.student.active_session_id) {
      await switchSession(store.student.active_session_id)
    }
    return true
  } catch {
    store.error = '姓名提交失败，请重试'
    return false
  }
}

export async function loadSessions(): Promise<void> {
  try {
    const res = await api.listSessions()
    store.sessions = res.items
    store.nextCursor = res.next_cursor
  } catch {
    /* 会话列表失败不阻塞主流程 */
  }
}

/** 切换会话前必须 abort 旧流，否则旧流会写进新会话的气泡 */
export async function switchSession(id: number): Promise<void> {
  controller?.abort()
  controller = null
  store.streaming = false
  resetChat()

  const detail = await api.sessionDetail(id)
  store.activeSessionId = id
  store.messages = detail.messages.map((m) => ({ ...m }))
}

/** 删除自己的会话：库里保留，只是对学生隐藏（软删除）。 */
export async function deleteSession(id: number): Promise<void> {
  if (store.activeSessionId === id) {
    controller?.abort()
    controller = null
    store.streaming = false
  }
  try {
    await api.deleteSession(id)
  } catch {
    store.error = '删除失败，请重试'
    return
  }
  store.sessions = store.sessions.filter((s) => s.id !== id)
  if (store.activeSessionId !== id) return

  // 删掉的是当前会话：切到剩下的最近一条，没有就新开一条
  resetChat()
  store.activeSessionId = null
  if (store.sessions.length > 0) {
    await switchSession(store.sessions[0].id)
  } else {
    await newSession()
  }
}

export async function loadOverview(): Promise<void> {
  try {
    store.overview = await api.overview()
  } catch {
    store.error = '学习情况加载失败'
  }
}

export async function newSession(): Promise<void> {
  controller?.abort()
  controller = null
  resetChat()
  const s = await api.createSession()
  store.activeSessionId = s.id
  store.sessions = [s, ...store.sessions]
  store.drawerOpen = false
}

function chatErrorMessage(code: string, retryable: boolean): string {
  switch (code) {
    case 'judge_unavailable':
      return '判定服务暂时不可用，本轮未计入，请稍后重试'
    case 'llm_error':
      return '回复生成失败，请稍后重试'
    case 'internal':
      return '服务器处理出错，请稍后重试；若持续出现，请联系老师'
    case 'http_401':
      return '登录已失效，请刷新页面后重新输入姓名'
    case 'http_404':
      return '当前会话不存在或已删除，请切换或新建会话'
    case 'http_422':
      return '消息不符合要求，请检查内容是否为空或超过 4000 字'
    case 'http_429':
      return '发送过于频繁，请稍后重试'
    default:
      if (/^http_5\d{2}$/.test(code)) {
        return `服务器暂时不可用（${code.slice(5)}），请稍后重试`
      }
      return retryable ? '本次请求暂时未能完成，请稍后重试' : '本次请求失败，请稍后再试'
  }
}

export async function sendMessage(text: string): Promise<void> {
  const content = text.trim()
  if (!content || store.streaming || store.activeSessionId === null) return

  store.error = ''
  store.messages.push({
    id: nextLocalId(),
    role: 'user',
    content,
    agent: null,
    created_at: new Date().toISOString(),
  })

  const assistant = {
    id: nextLocalId(),
    role: 'assistant' as const,
    content: '',
    agent: null,
    created_at: new Date().toISOString(),
    pending: true,
  }
  store.messages.push(assistant)
  store.streaming = true

  controller = new AbortController()
  const targetSession = store.activeSessionId

  try {
    await streamMessage(
      targetSession,
      content,
      {
        onDelta: (t) => {
          if (store.activeSessionId !== targetSession) return
          assistant.content += t
          assistant.pending = false
        },
        onReset: () => {
          if (store.activeSessionId !== targetSession) return
          assistant.content = ''
          assistant.pending = true
        },
        onDone: () => {
          if (store.activeSessionId !== targetSession) return
          // 回填真实 id（下轮刷新历史时需要）
          refreshTail()
        },
        onError: (code, retryable) => {
          if (store.activeSessionId !== targetSession) return
          store.error = chatErrorMessage(code, retryable)
          if (!assistant.content) {
            assistant.content = '（本轮没有返回内容）'
          }
          assistant.pending = false
        },
      },
      controller.signal,
    )
  } catch (e) {
    if (store.activeSessionId === targetSession && (e as Error).name !== 'AbortError') {
      store.error = '网络中断，请重试'
    }
  } finally {
    if (store.activeSessionId === targetSession) {
      store.streaming = false
      assistant.pending = false
      void loadSessions()
    }
  }
}

/** 流结束后拉一次会话详情，把乐观消息替换为真实 id */
async function refreshTail(): Promise<void> {
  const id = store.activeSessionId
  if (id === null) return
  try {
    const detail = await api.sessionDetail(id)
    if (store.activeSessionId !== id) return
    // 只替换尾部，避免闪烁
    const optimisticCount = store.messages.filter((m) => m.id < 0).length
    if (optimisticCount > 0) {
      store.messages = detail.messages.map((m) => ({ ...m }))
    }
  } catch {
    /* 静默失败，不影响交互 */
  }
}

export function abortStream(): void {
  controller?.abort()
  controller = null
}
