import { act, fireEvent, render, renderHook, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { LighthouseSttOverlay } from './components/LighthouseSttOverlay'
import { useWhisperRecorder } from './useWhisperRecorder'

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => {
    resolve = done
  })
  return { promise, resolve }
}

class FakeRecorder {
  static isTypeSupported = () => true
  static last: FakeRecorder
  state = 'inactive'
  mimeType = 'audio/webm'
  onstop?: () => void
  onerror?: () => void
  ondataavailable?: (event: { data: Blob }) => void
  data = new Blob(['audio'])

  start() {
    FakeRecorder.last = this
    this.state = 'recording'
  }

  stop() {
    this.state = 'inactive'
    queueMicrotask(() => {
      this.ondataavailable?.({ data: this.data })
      this.onstop?.()
    })
  }
}

const release = vi.fn()
const stream = { getTracks: () => [{ stop: release }] } as unknown as MediaStream
const getUserMedia = vi.fn<() => Promise<MediaStream>>()

beforeEach(() => {
  release.mockClear()
  getUserMedia.mockReset().mockResolvedValue(stream)
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } })
  vi.stubGlobal('MediaRecorder', FakeRecorder)
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function setup() {
  const transcribe = vi
    .fn<(_audio: Blob, _signal?: AbortSignal) => Promise<string>>()
    .mockResolvedValue('  바다가 좋아요  ')
  const onFinalResult = vi.fn()
  const hook = renderHook(() => useWhisperRecorder({ transcribe, onFinalResult }))
  const start = () =>
    act(async () => {
      await hook.result.current.start()
    })
  const stop = () =>
    act(async () => {
      hook.result.current.stop()
    })
  return { ...hook, transcribe, onFinalResult, start, stop }
}

describe('lighthouse microphone lifecycle', () => {
  it('releases the microphone and returns one trimmed result after stop', async () => {
    const { start, stop, result, transcribe, onFinalResult } = setup()
    await start()
    expect(result.current.status).toBe('recording')
    expect(transcribe).not.toHaveBeenCalled()
    await stop()
    expect(release).toHaveBeenCalledTimes(1)
    expect(transcribe).toHaveBeenCalledTimes(1)
    expect(onFinalResult).toHaveBeenCalledWith('바다가 좋아요')
    expect(result.current.status).toBe('idle')
  })

  it('does not request permission twice while the prompt is open', async () => {
    const prompt = deferred<MediaStream>()
    getUserMedia.mockReturnValue(prompt.promise)
    const { result } = setup()
    await act(async () => {
      const pending = [result.current.start(), result.current.start()]
      prompt.resolve(stream)
      await Promise.all(pending)
    })
    expect(getUserMedia).toHaveBeenCalledTimes(1)
  })

  it('releases a late permission grant after the overlay was removed', async () => {
    const prompt = deferred<MediaStream>()
    getUserMedia.mockReturnValueOnce(prompt.promise)
    const { result, unmount, transcribe } = setup()
    const pending = result.current.start()
    unmount()
    prompt.resolve(stream)
    await pending
    expect(release).toHaveBeenCalledTimes(1)
    expect(transcribe).not.toHaveBeenCalled()
  })

  it('does not upload when leaving during recording', async () => {
    const { start, unmount, transcribe } = setup()
    await start()
    unmount()
    await Promise.resolve()
    expect(release).toHaveBeenCalledTimes(1)
    expect(transcribe).not.toHaveBeenCalled()
  })

  it('discards queued stop events when the user leaves', async () => {
    const { start, result, transcribe } = setup()
    await start()
    await act(async () => {
      result.current.stop()
      result.current.reset()
    })
    expect(release).toHaveBeenCalledTimes(1)
    expect(transcribe).not.toHaveBeenCalled()
  })

  it('discards a late result after a new recording starts', async () => {
    const pending = deferred<string>()
    const { start, stop, result, transcribe, onFinalResult } = setup()
    transcribe.mockReturnValueOnce(pending.promise)
    await start()
    await stop()
    act(() => result.current.reset())
    await start()
    await act(async () => {
      pending.resolve('이전 대화')
    })
    expect(onFinalResult).not.toHaveBeenCalled()
    expect(result.current.status).toBe('recording')
    await stop()
    expect(onFinalResult).toHaveBeenCalledTimes(1)
    expect(onFinalResult).toHaveBeenCalledWith('바다가 좋아요')
  })

  it('shows a retry hint for an empty recording without sending the file', async () => {
    const { start, stop, result, transcribe } = setup()
    await start()
    FakeRecorder.last.data = new Blob()
    await stop()
    expect(transcribe).not.toHaveBeenCalled()
    expect(result.current.status).toBe('error')
    expect(result.current.errorMessage).toContain('다시')
  })

  it('releases the stream if the recorder cannot start', async () => {
    vi.spyOn(FakeRecorder.prototype, 'start').mockImplementationOnce(() => {
      throw new Error('recorder unavailable')
    })
    const { start, result } = setup()
    await start()
    expect(release).toHaveBeenCalledTimes(1)
    expect(result.current.status).toBe('error')
  })

  it('discards partial audio after a device error', async () => {
    const { start, result, transcribe } = setup()
    await start()
    await act(async () => {
      FakeRecorder.last.onerror?.()
    })
    expect(release).toHaveBeenCalledTimes(1)
    expect(result.current.status).toBe('error')
    expect(transcribe).not.toHaveBeenCalled()
  })
})

async function record() {
  for (const name of ['말하기 시작하기', '말하기 멈추기']) {
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name }))
    })
  }
}

describe('lighthouse review before submission', () => {
  it('shows a fallback hint and allows a retry without sending the draft', async () => {
    const reply = (text: string) => ({ ok: true, json: async () => ({ text, is_fallback: !text }) })
    const fetch = vi.fn().mockResolvedValueOnce(reply('')).mockResolvedValueOnce(reply('바다'))
    vi.stubGlobal('fetch', fetch)
    const onSubmit = vi.fn()
    render(<LighthouseSttOverlay visible disabled={false} onSubmit={onSubmit} />)
    await record()
    expect(screen.getByRole('alert').textContent).toContain('다시')
    expect(screen.queryByText('이대로 보낼래!')).toBeNull()
    await record()
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.getByText('바다')).toBeTruthy()
    expect(onSubmit).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('이대로 보낼래!'))
    expect(onSubmit).toHaveBeenCalledWith('바다')
  })

  it('asks for a shorter recording instead of silently truncating a draft', async () => {
    const text = '가'.repeat(501)
    vi.stubGlobal('fetch', async () => ({ ok: true, json: async () => ({ text }) }))
    const onSubmit = vi.fn()
    render(<LighthouseSttOverlay visible disabled={false} onSubmit={onSubmit} />)
    await record()
    expect(screen.getByRole('alert').textContent).toContain('짧게')
    expect(screen.queryByText('이대로 보낼래!')).toBeNull()
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it('stops waiting after 40 seconds and offers another attempt', async () => {
    vi.useFakeTimers()
    const send = vi.fn<typeof globalThis.fetch>(
      (_url, options) =>
        new Promise((_resolve, reject) => {
          options?.signal?.addEventListener('abort', () => reject(new Error('timeout')))
        }),
    )
    vi.stubGlobal('fetch', send)
    const onSubmit = vi.fn()
    render(<LighthouseSttOverlay visible disabled={false} onSubmit={onSubmit} />)
    await record()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(39_999)
    })
    expect(screen.queryByRole('alert')).toBeNull()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1)
    })
    expect(send.mock.calls[0][1]?.signal?.aborted).toBe(true)
    expect(screen.getByRole('alert').textContent).toContain('다시')
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it('aborts the HTTP request when the overlay is hidden', async () => {
    const pending = deferred<Response>()
    const fetch = vi.fn<typeof globalThis.fetch>().mockReturnValue(pending.promise)
    vi.stubGlobal('fetch', fetch)
    const props = { disabled: false, onSubmit: vi.fn() }
    const { rerender } = render(<LighthouseSttOverlay visible {...props} />)
    await record()
    rerender(<LighthouseSttOverlay visible={false} {...props} />)
    expect(fetch.mock.calls[0][1]?.signal?.aborted).toBe(true)
  })

  it('keeps a scripted preview local until confirmed', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const onSubmit = vi.fn()
    render(
      <LighthouseSttOverlay
        visible
        disabled={false}
        onSubmit={onSubmit}
        scriptedTranscript="등대"
      />,
    )
    await record()
    expect(screen.getByText('등대')).toBeTruthy()
    expect(fetch).not.toHaveBeenCalled()
    expect(onSubmit).not.toHaveBeenCalled()
  })
})
