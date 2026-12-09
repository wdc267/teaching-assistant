import { reactive } from 'vue'
import type { ChatMessage, SessionSummary, Student, StudentOverview } from '../api/client'

export interface UiMessage extends ChatMessage {
  pending?: boolean
}

export const store = reactive({
  student: null as Student | null,
  sessions: [] as SessionSummary[],
  nextCursor: null as string | null,
  activeSessionId: null as number | null,
  messages: [] as UiMessage[],
  streaming: false,
  error: '' as string,
  drawerOpen: false,
  overviewOpen: false,
  overview: null as StudentOverview | null,
})

let localId = -1

export function nextLocalId(): number {
  return localId--
}

export function resetChat(): void {
  store.messages = []
  store.streaming = false
  store.error = ''
}
