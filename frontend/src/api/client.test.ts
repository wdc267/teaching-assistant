import { describe, expect, it, vi } from 'vitest'
import { createSseParser } from './client'

function handlers() {
  return {
    onDelta: vi.fn(),
    onReset: vi.fn(),
    onDone: vi.fn(),
    onError: vi.fn(),
  }
}

describe('createSseParser', () => {
  it('解析完整事件块', () => {
    const h = handlers()
    const p = createSseParser(h)
    p.push('event: delta\ndata: {"text":"你好"}\n\n')
    expect(h.onDelta).toHaveBeenCalledWith('你好')
  })

  it('处理跨 chunk 的半行（最常见的真实 bug）', () => {
    const h = handlers()
    const p = createSseParser(h)
    p.push('event: delta\ndata: {"text":"你')
    expect(h.onDelta).not.toHaveBeenCalled()
    p.push('好"}\n\n')
    expect(h.onDelta).toHaveBeenCalledWith('你好')
  })

  it('一次 push 含多个事件', () => {
    const h = handlers()
    const p = createSseParser(h)
    p.push('event: delta\ndata: {"text":"a"}\n\nevent: delta\ndata: {"text":"b"}\n\n')
    expect(h.onDelta).toHaveBeenNthCalledWith(1, 'a')
    expect(h.onDelta).toHaveBeenNthCalledWith(2, 'b')
  })

  it('跨事件边界被切碎也能拼回', () => {
    const h = handlers()
    const p = createSseParser(h)
    const full = 'event: done\ndata: {}\n\n'
    for (const ch of full) p.push(ch)
    expect(h.onDone).toHaveBeenCalledTimes(1)
  })

  it('reset 与 error 事件', () => {
    const h = handlers()
    const p = createSseParser(h)
    p.push('event: reset\ndata: {"reason":"guard"}\n\n')
    p.push('event: error\ndata: {"code":"llm_timeout","retryable":true}\n\n')
    expect(h.onReset).toHaveBeenCalledTimes(1)
    expect(h.onError).toHaveBeenCalledWith('llm_timeout', true)
  })

  it('忽略心跳与非法 JSON', () => {
    const h = handlers()
    const p = createSseParser(h)
    p.push(': keep-alive\n\n')
    p.push('event: delta\ndata: not-json\n\n')
    expect(h.onDelta).not.toHaveBeenCalled()
  })

  // sse_starlette 默认用 CRLF 输出。只认 '\n\n' 会导致整个流零事件、
  // 界面一直转圈，刷新后才从历史接口看到回复。
  it('解析 CRLF 分隔的事件（sse_starlette 的实际输出）', () => {
    const h = handlers()
    const p = createSseParser(h)
    p.push('event: delta\r\ndata: {"text":"你好"}\r\n\r\n')
    expect(h.onDelta).toHaveBeenCalledWith('你好')
  })

  it('CRLF 事件跨 chunk 被切碎也能拼回', () => {
    const h = handlers()
    const p = createSseParser(h)
    const full = 'event: delta\r\ndata: {"text":"你好"}\r\n\r\nevent: done\r\ndata: {}\r\n\r\n'
    for (const ch of full) p.push(ch)
    expect(h.onDelta).toHaveBeenCalledWith('你好')
    expect(h.onDone).toHaveBeenCalledTimes(1)
  })

  it('同一 chunk 内多个 CRLF 事件全部解析', () => {
    const h = handlers()
    const p = createSseParser(h)
    p.push(
      'event: delta\r\ndata: {"text":"a"}\r\n\r\n' +
        'event: delta\r\ndata: {"text":"b"}\r\n\r\n' +
        'event: done\r\ndata: {}\r\n\r\n',
    )
    expect(h.onDelta).toHaveBeenNthCalledWith(1, 'a')
    expect(h.onDelta).toHaveBeenNthCalledWith(2, 'b')
    expect(h.onDone).toHaveBeenCalledTimes(1)
  })

  it('CRLF 心跳不当作事件', () => {
    const h = handlers()
    const p = createSseParser(h)
    p.push(': ping - 2026-12-09 10:00:00\r\n\r\n')
    p.push('event: delta\r\ndata: {"text":"ok"}\r\n\r\n')
    expect(h.onDelta).toHaveBeenCalledTimes(1)
    expect(h.onDelta).toHaveBeenCalledWith('ok')
  })
})
