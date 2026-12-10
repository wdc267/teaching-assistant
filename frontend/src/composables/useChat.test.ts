import { beforeEach, describe, expect, it, vi } from 'vitest'
import { effect } from 'vue'
import { api, streamMessage } from '../api/client'
import { resetChat, store } from '../stores/chat'
import { sendMessage } from './useChat'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: { ...actual.api, listSessions: vi.fn() },
    streamMessage: vi.fn(),
  }
})

beforeEach(() => {
  vi.resetAllMocks()
  resetChat()
  store.activeSessionId = 1
  store.sessions = []
  vi.mocked(api.listSessions).mockResolvedValue({ items: [], next_cursor: null })
})

describe('超长消息', () => {
  it('超过 4000 字只在本地提示，不发请求、不插气泡', async () => {
    const sent = await sendMessage('你'.repeat(4001))

    expect(sent).toBe(false)
    expect(streamMessage).not.toHaveBeenCalled()
    expect(store.messages).toEqual([])
    expect(store.streaming).toBe(false)
    expect(store.error).toContain('4001')
    expect(store.error).toContain('4000')
  })

  it('正好 4000 字正常发出', async () => {
    vi.mocked(streamMessage).mockImplementation(async (_id, _text, handlers) => {
      handlers.onDelta('好的')
      handlers.onDone()
    })

    const sent = await sendMessage('你'.repeat(4000))

    expect(sent).toBe(true)
    expect(streamMessage).toHaveBeenCalledTimes(1)
    expect(store.messages).toHaveLength(2)
  })

  it('超长内容被拦下后输入框可恢复（返回 false）', async () => {
    // Composer 依据返回值决定是否把原文放回输入框
    const sent = await sendMessage('a'.repeat(5000))
    expect(sent).toBe(false)
  })
})

describe('请求结束态', () => {
  it('流正常结束后气泡不残留 pending', async () => {
    vi.mocked(streamMessage).mockImplementation(async (_id, _text, handlers) => {
      handlers.onDelta('好的')
      handlers.onDone()
    })

    await sendMessage('列表怎么添加元素')

    expect(store.messages.at(-1)?.pending).toBe(false)
    expect(store.messages.at(-1)?.content).toBe('好的')
    expect(store.streaming).toBe(false)
  })

  // 回归：乐观消息曾以原始对象 push，onDelta 改的是原始对象而非代理，
  // 依赖更新不触发 → 气泡永远转圈，刷新后才看到回复。
  it('流式增量必须触发响应式更新', async () => {
    let renders = 0
    const stop = effect(() => {
      const last = store.messages.at(-1)
      if (last) {
        void last.content
        void last.pending
      }
      renders++
    })
    const base = renders

    vi.mocked(streamMessage).mockImplementation(async (_id, _text, handlers) => {
      handlers.onDelta('增量')
    })

    await sendMessage('列表怎么添加元素')
    stop()

    expect(renders - base).toBeGreaterThan(1)
  })

  it('流被中断且无 onDone 时，气泡也会退出加载态', async () => {
    vi.mocked(streamMessage).mockImplementation(async (_id, _text, handlers) => {
      handlers.onDelta('半截')
      throw new TypeError('Failed to fetch')
    })

    await sendMessage('列表怎么添加元素')

    expect(store.messages.at(-1)?.pending).toBe(false)
    expect(store.streaming).toBe(false)
    expect(store.error).toBe('网络中断，请重试')
  })
})

describe('sendMessage 错误提示', () => {
  it.each([
    ['judge_unavailable', true, '判定服务暂时不可用，本轮未计入，请稍后重试'],
    ['llm_error', true, '回复生成失败，请稍后重试'],
    ['rate_limited', true, '发送过于频繁，请先消化一下刚才的提示再继续'],
    ['busy', true, '现在提问的同学有点多，请稍等片刻再发一次'],
    ['internal', true, '服务器处理出错，请稍后重试；若持续出现，请联系老师'],
    ['http_401', false, '登录已失效，请刷新页面后重新输入姓名'],
    ['http_404', false, '当前会话不存在或已删除，请切换或新建会话'],
    ['http_422', false, '消息不符合要求，请检查内容是否为空或超过 4000 字'],
    ['http_429', false, '发送过于频繁，请稍后重试'],
    ['http_500', true, '服务器暂时不可用（500），请稍后重试'],
    ['http_503', true, '服务器暂时不可用（503），请稍后重试'],
    ['unknown', true, '本次请求暂时未能完成，请稍后重试'],
    ['unknown', false, '本次请求失败，请稍后再试'],
  ])('%s 使用对应提示而不是笼统的网络错误', async (code, retryable, message) => {
    vi.mocked(streamMessage).mockImplementation(async (_id, _text, handlers) => {
      handlers.onError(code, retryable)
    })

    await sendMessage('列表怎么添加元素')

    expect(store.error).toBe(message)
    expect(store.messages.at(-1)?.content).toBe('（本轮没有返回内容）')
    expect(store.messages.at(-1)?.pending).toBe(false)
    expect(store.streaming).toBe(false)
  })

  it('判定失败时保留服务端已返回的说明', async () => {
    vi.mocked(streamMessage).mockImplementation(async (_id, _text, handlers) => {
      handlers.onDelta('判定服务暂时不可用，这一轮不计入。')
      handlers.onError('judge_unavailable', true)
    })

    await sendMessage('我不太会')

    expect(store.error).toContain('判定服务')
    expect(store.messages.at(-1)?.content).toBe('判定服务暂时不可用，这一轮不计入。')
  })

  it('fetch 或流读取失败才显示网络中断', async () => {
    vi.mocked(streamMessage).mockRejectedValue(new TypeError('Failed to fetch'))

    await sendMessage('我不太会')

    expect(store.error).toBe('网络中断，请重试')
    expect(store.streaming).toBe(false)
  })

  it('主动中止不显示错误', async () => {
    const error = new Error('aborted')
    error.name = 'AbortError'
    vi.mocked(streamMessage).mockRejectedValue(error)

    await sendMessage('我不太会')

    expect(store.error).toBe('')
    expect(store.streaming).toBe(false)
  })

  it('切换会话后旧流的错误事件不污染新会话', async () => {
    vi.mocked(streamMessage).mockImplementation(async (_id, _text, handlers) => {
      store.activeSessionId = 2
      resetChat()
      handlers.onError('internal', true)
    })

    await sendMessage('我不太会')

    expect(store.error).toBe('')
    expect(store.messages).toEqual([])
  })

  it('切换会话后旧流的网络异常不污染新会话', async () => {
    vi.mocked(streamMessage).mockImplementation(async () => {
      store.activeSessionId = 2
      resetChat()
      throw new TypeError('Failed to fetch')
    })

    await sendMessage('我不太会')

    expect(store.error).toBe('')
    expect(store.messages).toEqual([])
  })
})
