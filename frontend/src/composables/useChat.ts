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

export async function newSession(): Promise<void> {
  controller?.abort()
  controller = null
  resetChat()
  const s = await api.createSession()
  store.activeSessionId = s.id
  store.sessions = [s, ...store.sessions]
  store.drawerOpen = false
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
          store.error = retryable ? '连接暂时不稳定，可以再发一次' : '出现错误，请稍后再试'
          if (!assistant.content) {
            assistant.content = '（本轮没有返回内容）'
          }
          assistant.pending = false
          void code
        },
      },
      controller.signal,
    )
  } catch (e) {
    if ((e as Error).name !== 'AbortError') {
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
