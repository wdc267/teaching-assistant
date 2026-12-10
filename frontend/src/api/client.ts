export interface Student {
  student_id: number
  name: string
  active_session_id: number | null
}

export interface SessionSummary {
  id: number
  title: string
  created_at: string
  updated_at: string
  message_count: number
}

export interface ChatMessage {
  id: number
  role: 'user' | 'assistant'
  content: string
  agent: string | null
  created_at: string
}

export interface RecentTask {
  task: string
  last_at: string
}

export interface StudentOverview {
  session_count: number
  turn_count: number
  task_count: number
  active_days: number
  recent_tasks: RecentTask[]
}

export type SseEvent =
  | { event: 'delta'; data: { text: string } }
  | { event: 'reset'; data: { reason: string } }
  | { event: 'done'; data: Record<string, unknown> }
  | { event: 'error'; data: { code: string; retryable: boolean } }

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

/** 与后端 `schemas.SendIn.max_length` 保持一致，超长在前端就拦下，不发请求。 */
export const MAX_MESSAGE_CHARS = 4000

/** 按 Unicode 码点计数：JS 的 `.length` 会把 emoji 算 2 个，导致前端比后端更早拒绝。 */
export function messageLength(text: string): number {
  return [...text].length
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  if (!res.ok) {
    const detail = await res.text().catch(() => '')
    throw new ApiError(res.status, detail || res.statusText)
  }
  if (res.status === 204) return undefined as T
  return res.json() as Promise<T>
}

export const api = {
  lookup: (name: string) =>
    request<Student>('/api/students/lookup', {
      method: 'POST',
      body: JSON.stringify({ name }),
    }),

  me: () => request<Student>('/api/me'),

  listSessions: (cursor?: string | null) =>
    request<{ items: SessionSummary[]; next_cursor: string | null }>(
      `/api/sessions${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''}`,
    ),

  createSession: () => request<SessionSummary>('/api/sessions', { method: 'POST' }),

  deleteSession: (id: number) =>
    request<void>(`/api/sessions/${id}`, { method: 'DELETE' }),

  sessionDetail: (id: number) =>
    request<{ session: SessionSummary; messages: ChatMessage[] }>(`/api/sessions/${id}`),

  overview: () => request<StudentOverview>('/api/me/overview'),

  /** 删掉本人全部数据（硬删除）。成功后 cookie 也失效，需要重新输入姓名。 */
  deleteMe: () => request<void>('/api/students/me', { method: 'DELETE' }),
}

/** 导出链接：同源请求会自动带 cookie，用 <a download> 交给浏览器处理。 */
export const exportMeUrl = '/api/students/me/export'

export interface SseHandlers {
  onDelta: (text: string) => void
  onReset: () => void
  onDone: () => void
  onError: (code: string, retryable: boolean) => void
}

/**
 * 事件分隔：SSE 规范允许 LF、CRLF、CR 三种换行。
 * sse_starlette 用 CRLF 输出（`event: x\r\ndata: y\r\n\r\n`），
 * 只按 '\n\n' 切分会永远匹配不到——表现为流期间界面一直转圈，
 * 刷新后靠历史接口才看到回复。
 */
const EVENT_SEP = /\r\n\r\n|\n\n|\r\r/
const LINE_SEP = /\r\n|\n|\r/

/**
 * 增量 SSE 解析器：接收任意切分的文本块，产出完整事件。
 * 独立成纯函数是为了能单测"半行跨 chunk"这种真实 bug（见 client.test.ts）。
 */
export function createSseParser(handlers: SseHandlers) {
  let buffer = ''

  function handleBlock(block: string): void {
    let eventName = ''
    const dataLines: string[] = []

    for (const line of block.split(LINE_SEP)) {
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim()
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).replace(/^ /, ''))
      }
      // ':' 开头是注释/心跳，忽略
    }

    if (dataLines.length === 0) return
    try {
      dispatch(eventName, JSON.parse(dataLines.join('\n')), handlers)
    } catch {
      /* 忽略无法解析的保活帧 / 心跳 */
    }
  }

  return {
    push(chunk: string): void {
      buffer += chunk

      let match = EVENT_SEP.exec(buffer)
      while (match) {
        handleBlock(buffer.slice(0, match.index))
        buffer = buffer.slice(match.index + match[0].length)
        // 重新从头匹配：buffer 已变化，lastIndex 不再有意义
        EVENT_SEP.lastIndex = 0
        match = EVENT_SEP.exec(buffer)
      }
    },
  }
}

/**
 * 发送消息并解析 SSE。
 * 手写而不是 EventSource：需要 POST + 可中止。
 */
export async function streamMessage(
  sessionId: number,
  content: string,
  handlers: SseHandlers,
  signal: AbortSignal,
): Promise<void> {
  const res = await fetch(`/api/sessions/${sessionId}/messages`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content }),
    signal,
    credentials: 'same-origin',
  })

  if (!res.ok || !res.body) {
    handlers.onError('http_' + res.status, res.status >= 500)
    return
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  const parser = createSseParser(handlers)

  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    parser.push(decoder.decode(value, { stream: true }))
  }
}

function dispatch(
  event: string,
  data: any,
  handlers: {
    onDelta: (t: string) => void
    onReset: () => void
    onDone: () => void
    onError: (code: string, retryable: boolean) => void
  },
) {
  switch (event) {
    case 'delta':
      handlers.onDelta(data.text ?? '')
      break
    case 'reset':
      handlers.onReset()
      break
    case 'done':
      handlers.onDone()
      break
    case 'error':
      handlers.onError(data.code ?? 'unknown', data.retryable ?? false)
      break
  }
}
