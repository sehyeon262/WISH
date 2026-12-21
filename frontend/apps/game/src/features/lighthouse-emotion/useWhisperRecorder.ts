import { useCallback, useEffect, useRef, useState } from 'react'

export type WhisperRecorderStatus = 'idle' | 'recording' | 'transcribing' | 'denied' | 'error'

interface UseWhisperRecorderOptions {
  transcribe: (audio: Blob, signal: AbortSignal) => Promise<string>
  onFinalResult?: (transcript: string) => void
}

interface UseWhisperRecorderResult {
  supported: boolean
  status: WhisperRecorderStatus
  errorMessage: string | null
  start: () => Promise<void>
  stop: () => void
  reset: () => void
}

function isMediaRecorderSupported(): boolean {
  if (typeof window === 'undefined') return false
  if (typeof window.MediaRecorder === 'undefined') return false
  if (typeof navigator === 'undefined') return false
  return Boolean(navigator.mediaDevices?.getUserMedia)
}

function pickMimeType(): string | undefined {
  if (typeof MediaRecorder === 'undefined') return undefined
  const candidates = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg']
  for (const mime of candidates) {
    if (MediaRecorder.isTypeSupported(mime)) return mime
  }
  return undefined
}

interface Recording {
  controller: AbortController
  stream?: MediaStream
  recorder?: MediaRecorder
  stopRequested: boolean
}

function releaseMicrophone(recording: Recording) {
  const { recorder, stream } = recording
  if (recorder) {
    recorder.ondataavailable = null
    recorder.onerror = null
    recorder.onstop = null
    if (recorder.state !== 'inactive') {
      try {
        recorder.stop()
      } catch {
        // Always release the tracks even if stopping the recorder failed.
      }
    }
  }
  stream?.getTracks().forEach(track => track.stop())
  recording.stream = undefined
  recording.recorder = undefined
}

export function useWhisperRecorder({
  transcribe,
  onFinalResult,
}: UseWhisperRecorderOptions): UseWhisperRecorderResult {
  const supported = isMediaRecorderSupported()
  const active = useRef<Recording | null>(null)
  const [status, setStatus] = useState<WhisperRecorderStatus>('idle')
  const [errorMessage, setErrorMessage] = useState<string | null>(null)

  // Hide/unmount cancels the entire attempt. Only an explicit stop may submit audio.
  const cancel = useCallback(() => {
    const recording = active.current
    if (!recording) return
    active.current = null
    recording.controller.abort()
    releaseMicrophone(recording)
  }, [])

  useEffect(() => cancel, [cancel])

  const reset = useCallback(() => {
    cancel()
    setStatus('idle')
    setErrorMessage(null)
  }, [cancel])

  const fail = useCallback(
    (message: string, denied = false) => {
      cancel()
      setStatus(denied ? 'denied' : 'error')
      setErrorMessage(message)
    },
    [cancel],
  )

  const start = useCallback(async () => {
    if (!supported || active.current) return
    const recording: Recording = { controller: new AbortController(), stopRequested: false }
    active.current = recording
    const { signal } = recording.controller
    setErrorMessage(null)

    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
          channelCount: 1,
          sampleRate: 16000,
        },
      })
      // Browser permission prompts can outlive the overlay.
      recording.stream = stream
      if (signal.aborted) {
        releaseMicrophone(recording)
        return
      }

      const mimeType = pickMimeType()
      const recorder = mimeType
        ? new MediaRecorder(stream, { mimeType })
        : new MediaRecorder(stream)
      recording.recorder = recorder
      const chunks: Blob[] = []
      recorder.ondataavailable = event => {
        if (event.data.size > 0) chunks.push(event.data)
      }
      recorder.onerror = () => {
        if (!signal.aborted) fail('녹음이 끊겼어. 다시 말해 줄래?')
      }
      recorder.onstop = async () => {
        if (signal.aborted) return
        releaseMicrophone(recording)
        if (!recording.stopRequested || chunks.length === 0) {
          fail('녹음이 잘 안 됐어. 마이크를 누르고 다시 말해 줄래?')
          return
        }

        const blob = new Blob(chunks, { type: recorder.mimeType || mimeType || 'audio/webm' })
        try {
          const text = (await transcribe(blob, signal)).trim()
          if (signal.aborted) return
          if (!text) {
            fail('말을 알아듣지 못했어. 다시 말해 줄래?')
            return
          }
          active.current = null
          setStatus('idle')
          onFinalResult?.(text)
        } catch {
          if (!signal.aborted) fail('말을 글자로 바꾸지 못했어. 잠시 후 다시 말해 줄래?')
        }
      }
      recorder.start()
      setStatus('recording')
    } catch (error) {
      if (signal.aborted) return
      const name = (error as Error)?.name
      if (name === 'NotAllowedError' || name === 'SecurityError') {
        fail('마이크를 쓸 수 있게 허락해 주세요.', true)
      } else {
        fail('마이크를 시작하지 못했어요. 다시 눌러 주세요.')
      }
    }
  }, [supported, transcribe, onFinalResult, fail])

  const stop = useCallback(() => {
    const recording = active.current
    if (!recording?.recorder || recording.stopRequested) return
    recording.stopRequested = true
    setStatus('transcribing')
    try {
      recording.recorder.stop()
    } catch {
      fail('녹음을 마치지 못했어. 다시 말해 줄래?')
    }
  }, [fail])

  return { supported, status, errorMessage, start, stop, reset }
}
