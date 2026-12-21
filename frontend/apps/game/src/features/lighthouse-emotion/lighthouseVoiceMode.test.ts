import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  getLighthouseDemoTranscript,
  useLighthouseEmotionSession,
} from './useLighthouseEmotionSession'

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllEnvs()
  vi.unstubAllGlobals()
})

async function session(mode?: string) {
  vi.stubEnv('VITE_LIGHTHOUSE_STT_MODE', mode)
  vi.useFakeTimers()
  const send = vi.fn(async (url: string, _options: RequestInit) => ({
    ok: true,
    json: async () =>
      url.endsWith('/chat')
        ? { npc_message: '어서 와', is_fallback: false }
        : { data: { sessionId: 42 } },
  }))
  vi.stubGlobal('fetch', send)
  const { result } = renderHook(() => useLighthouseEmotionSession({ patientProfileId: 1 }))
  await act(async () => {
    await result.current.start()
  })
  const submit = async (text: string) => {
    await act(async () => {
      const task = result.current.submitSttInput(text)
      await vi.runAllTimersAsync()
      await task
    })
  }
  const bodies = (path: string) =>
    send.mock.calls
      .filter(([url]) => url.endsWith(path))
      .map(([, options]) => JSON.parse(String(options.body)))
  return { submit, bodies, result }
}

describe('lighthouse voice mode', () => {
  it.each([undefined, 'demo', 'typo'])('keeps the two scripted turns in %s mode', async mode => {
    const { submit, bodies, result } = await session(mode)
    for (const step of [0, 1]) {
      const preview = getLighthouseDemoTranscript(step)
      expect(preview).toBeTruthy()
      await submit(preview ?? '')
      expect(bodies('/turns')[step].selectedChoice.text).toBe(preview)
    }
    expect(bodies('/chat')).toHaveLength(0)
    expect(result.current.state.status).toBe('waiting_final_close')
  })

  it('uses the confirmed words in chat and the turn request in live mode', async () => {
    const { submit, bodies, result } = await session('live')
    expect(getLighthouseDemoTranscript(0)).toBeUndefined()
    await submit('오늘은 바다에 갔어')
    await submit('조개를 찾았어')
    expect(bodies('/chat').map(body => body.user_message)).toEqual([
      '오늘은 바다에 갔어',
      '조개를 찾았어',
    ])
    expect(bodies('/turns').map(body => body.selectedChoice.text)).toEqual([
      '오늘은 바다에 갔어',
      '조개를 찾았어',
    ])
    expect(result.current.state.status).toBe('showing_response')
  })

  it('does not replace a blank live transcript with a scripted turn', async () => {
    const { submit, bodies } = await session('live')
    await submit('  ')
    expect(bodies('/turns')).toHaveLength(0)
    expect(bodies('/chat')).toHaveLength(0)
  })

  it('hides the recorder before the finish request resolves', async () => {
    const { result } = await session('live')
    act(() => result.current.advance())
    act(() => result.current.advance())
    expect(result.current.state.status).toBe('entry_question')
    let resolve!: (value: Response) => void
    const pending = new Promise<Response>(done => {
      resolve = done
    })
    vi.stubGlobal('fetch', () => pending)
    let finish!: Promise<void>
    act(() => {
      finish = result.current.finish()
    })
    expect(result.current.state.status).toBe('submitting_chat')
    await act(async () => {
      resolve({ ok: true, json: async () => ({ data: { closingLines: ['안녕'] } }) } as Response)
      await finish
    })
    expect(result.current.state.status).toBe('waiting_final_close')
  })
})
