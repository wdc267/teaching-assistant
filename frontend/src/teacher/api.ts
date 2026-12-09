export interface TeacherStudentRow {
  student_id: number
  name: string
  turn_count: number
  task_count: number
  last_seen_at: string
  last_active_at: string | null
  state: string | null
  wrong_streak: number
  correct_streak: number
}

export interface TeacherSessionRow {
  id: number
  title: string
  state: string
  wrong_streak: number
  correct_streak: number
  task: string | null
  core_confusion: string | null
  created_at: string
  updated_at: string
  deleted_at: string | null
  message_count: number
}

export interface TeacherStudentDetail {
  student: {
    student_id: number
    name: string
    created_at: string
    last_seen_at: string
  }
  stats: {
    session_count: number
    deleted_session_count: number
    turn_count: number
    task_count: number
  }
  sessions: TeacherSessionRow[]
}

export interface TeacherMessage {
  id: number
  role: string
  content: string
  agent: string | null
  intent: string | null
  verdict: string | null
  confidence: number | null
  core_confusion: string | null
  state_before: string | null
  state_after: string | null
  guard_hit: boolean
  latency_ms: number | null
  created_at: string
}

export interface TeacherSessionDetail {
  session: TeacherSessionRow & {
    student_id: number
    student_name: string
    summary: string | null
  }
  messages: TeacherMessage[]
}

export class TeacherError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  if (!res.ok) {
    const detail = await res.text().catch(() => '')
    throw new TeacherError(res.status, detail || res.statusText)
  }
  if (res.status === 204) return undefined as T
  return res.json() as Promise<T>
}

export const teacherApi = {
  login: (password: string) =>
    request<{ ok: boolean }>('/api/teacher/login', {
      method: 'POST',
      body: JSON.stringify({ password }),
    }),

  logout: () => request<{ ok: boolean }>('/api/teacher/logout', { method: 'POST' }),

  me: () => request<{ ok: boolean; enabled: boolean }>('/api/teacher/me'),

  students: () => request<{ items: TeacherStudentRow[] }>('/api/teacher/students'),

  student: (id: number) => request<TeacherStudentDetail>(`/api/teacher/students/${id}`),

  deleteStudent: (id: number) =>
    request<void>(`/api/teacher/students/${id}`, { method: 'DELETE' }),

  session: (id: number) => request<TeacherSessionDetail>(`/api/teacher/sessions/${id}`),

  deleteSession: (id: number) =>
    request<void>(`/api/teacher/sessions/${id}`, { method: 'DELETE' }),

  exportUrl: (anonymize: boolean) =>
    `/api/teacher/export.csv${anonymize ? '?anonymize=1' : ''}`,
}
