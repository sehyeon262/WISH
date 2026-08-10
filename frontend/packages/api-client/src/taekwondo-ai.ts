import axios from 'axios'

const AI_BASE_URL = (import.meta.env.VITE_AI_BASE_URL ?? 'http://localhost:8001/api/v1').replace(
  /\/$/,
  '',
)

export const aiApiClient = axios.create({
  baseURL: AI_BASE_URL,
  timeout: 20_000,
})

export type TaegeukAnalyzeRequest = {
  session_id?: string
  movement_name: string
  sequence: number[][][]
  input_normalized: boolean
  pass_threshold?: number
}

export type TaegeukAnalyzeResponse = {
  session_id: string | null
  target_movement_index: number
  target_movement_name: string
  score: number
  pass_threshold: number
  passed: boolean
  scoring_method: string
  worst_joint: string
  weakest_body_part: string
  feedback_summary: string
}

export type TaekwondoPoseLandmarkRequest = {
  name: string
  x: number
  y: number
  z?: number
  visibility?: number
}

export type TaekwondoPoseFrameRequest = {
  timestamp_ms: number
  landmarks: TaekwondoPoseLandmarkRequest[]
  mirrored: boolean
}

export type TaekwondoCalibrationRequest = {
  frame: TaekwondoPoseFrameRequest
  stable_frame_count: number
  target_stable_frames: number
}

export type TaekwondoTrackingQuality = {
  quality_score: number
  missing_landmarks: string[]
  landmark_completeness: number
  mean_confidence: number
}

export type TaekwondoCalibrationResponse = {
  tracking: 'tracking_ok' | 'tracking_low' | 'tracking_lost'
  tracking_quality: TaekwondoTrackingQuality
  stable_frame_count: number
  target_stable_frames: number
  frames_remaining: number
  calibration_status: 'collecting' | 'calibrated' | 'reposition_required'
  is_calibrated: boolean
  failure_reason: string | null
  reference_hip_center: { x: number; y: number } | null
  reference_scale: number | null
}

export async function analyzeTaegeuk1Motion(
  payload: TaegeukAnalyzeRequest,
): Promise<TaegeukAnalyzeResponse> {
  const response = await aiApiClient.post<TaegeukAnalyzeResponse>(
    '/taekwondo/taegeuk1/analyze',
    payload,
    {
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
      },
    },
  )
  return response.data
}

export async function calibrateTaekwondoPose(
  payload: TaekwondoCalibrationRequest,
): Promise<TaekwondoCalibrationResponse> {
  const response = await aiApiClient.post<TaekwondoCalibrationResponse>(
    '/taekwondo/calibrate',
    payload,
    {
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
      },
    },
  )
  return response.data
}
