from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.api.v1.gymnastics_shared import (
    build_feedback_tts_response,
    build_replay_metadata_response,
    daniel_forward_bend_evaluator,
    daniel_forward_press_evaluator,
    daniel_left_side_bend_evaluator,
    daniel_right_side_bend_evaluator,
    daniel_upward_press_evaluator,
    logger,
    normalizer,
    to_motion_replay_pose_response,
)
from app.schemas.gymnastics import (
    DanielForwardBendEvaluationRequest,
    DanielForwardBendEvaluationResponse,
    DanielForwardBendFeaturesResponse,
    DanielForwardPressEvaluationRequest,
    DanielForwardPressEvaluationResponse,
    DanielForwardPressFeaturesResponse,
    DanielLeftSideBendEvaluationRequest,
    DanielLeftSideBendEvaluationResponse,
    DanielLeftSideBendFeaturesResponse,
    DanielRightSideBendEvaluationRequest,
    DanielRightSideBendEvaluationResponse,
    DanielRightSideBendFeaturesResponse,
    DanielStretchEvaluationRequest,
    DanielStretchEvaluationResponse,
    DanielUpwardPressEvaluationRequest,
    DanielUpwardPressEvaluationResponse,
    DanielUpwardPressFeaturesResponse,
    NormalizedPoseResponse,
)
from app.schemas.gymnastics.daniel import (
    DanielStretchMotionId,
    StretchHoldEvaluationRequestBase,
    StretchHoldEvaluationResponseBase,
)
from app.services.gymnastics.constants import (
    DANIEL_FORWARD_BEND_MOTION_NAME,
    DANIEL_FORWARD_PRESS_MOTION_NAME,
    DANIEL_LEFT_SIDE_BEND_MOTION_NAME,
    DANIEL_RIGHT_SIDE_BEND_MOTION_NAME,
    DANIEL_UPWARD_PRESS_MOTION_NAME,
)
from app.services.gymnastics.evaluators.base import BaseHoldEvaluator
from app.services.gymnastics.features.daniel_forward_bend_features import (
    extract_daniel_forward_bend_features,
)
from app.services.gymnastics.features.daniel_forward_press_features import (
    extract_daniel_forward_press_features,
)
from app.services.gymnastics.features.daniel_left_side_bend_features import (
    extract_daniel_left_side_bend_features,
)
from app.services.gymnastics.features.daniel_right_side_bend_features import (
    extract_daniel_right_side_bend_features,
)
from app.services.gymnastics.features.daniel_upward_press_features import (
    extract_daniel_upward_press_features,
)

router = APIRouter()


def _resolve_daniel_response_frame_label(result: object) -> str:
    frame_label = getattr(result, "frame_label", None)
    if frame_label is not None:
        return frame_label
    if getattr(result, "tracking", None) != "tracking_ok":
        return "tracking_low"
    if getattr(result, "state", None) in {"holding", "complete"}:
        return "motion_present"
    return "guidance_needed"


def _resolve_daniel_response_guidance_code(result: object) -> str | None:
    return getattr(result, "guidance_code", None) or getattr(result, "displayed_feedback_code", None)


def _resolve_daniel_response_guidance_text(result: object) -> str | None:
    return getattr(result, "guidance_text", None) or getattr(result, "displayed_feedback_text", None)


def _build_daniel_replay_metadata(result: object, timestamp_ms: int):
    return build_replay_metadata_response(
        motion_id=getattr(result, "motion_id", None),
        timestamp_ms=timestamp_ms,
        tracking=getattr(result, "tracking", None),
        frame_label=_resolve_daniel_response_frame_label(result),
        state=getattr(result, "state", None),
        hold_duration_ms=getattr(result, "hold_duration_ms", None),
        hold_completed=getattr(result, "hold_completed", None),
        guidance_code=_resolve_daniel_response_guidance_code(result),
        guidance_text=_resolve_daniel_response_guidance_text(result),
    )


_Response = TypeVar("_Response", bound=StretchHoldEvaluationResponseBase)


def _evaluate_daniel(
    payload: StretchHoldEvaluationRequestBase,
    *,
    evaluator: BaseHoldEvaluator,
    extract_features: Callable[..., object],
    feature_model: type[BaseModel],
    response_model: type[_Response],
) -> _Response:
    """Run one hold evaluator. Only forward press uses a wrist baseline."""
    forward_press = isinstance(payload, DanielForwardPressEvaluationRequest)
    wrist_input = {}
    if forward_press:
        wrist_input = {
            "baseline_left_wrist_forward": payload.baseline_left_wrist_forward,
            "baseline_right_wrist_forward": payload.baseline_right_wrist_forward,
        }

    try:
        normalized = normalizer.normalize(payload.frame)
        result = evaluator.evaluate(
            frame=normalized,
            step_count=0,
            target_steps=1,
            previous_state=payload.previous_state,
            reference_hip_x=payload.reference_hip_x,
            reference_hip_y=payload.reference_hip_y,
            reference_scale=payload.reference_scale,
            displayed_feedback_code=payload.displayed_feedback_code,
            displayed_feedback_text=payload.displayed_feedback_text,
            displayed_feedback_frames=payload.displayed_feedback_frames,
            candidate_feedback_code=payload.candidate_feedback_code,
            candidate_feedback_text=payload.candidate_feedback_text,
            candidate_feedback_streak=payload.candidate_feedback_streak,
            representative_feedback_totals=payload.representative_feedback_totals,
            representative_feedback_code=payload.representative_feedback_code,
            representative_feedback_text=payload.representative_feedback_text,
            representative_feedback_frames=payload.representative_feedback_frames,
            target_hold_ms=payload.target_hold_ms,
            hold_duration_ms=payload.hold_duration_ms,
            hold_last_timestamp_ms=payload.hold_last_timestamp_ms,
            **wrist_input,
        )
        # The evaluator can establish a new baseline on this very frame.
        wrist_output = {}
        if forward_press:
            wrist_output = {
                "baseline_left_wrist_forward": result.baseline_left_wrist_forward,
                "baseline_right_wrist_forward": result.baseline_right_wrist_forward,
            }
        features = extract_features(
            normalized,
            reference_hip_x=result.reference_hip_x,
            reference_hip_y=result.reference_hip_y,
            reference_scale=result.reference_scale,
            **wrist_output,
        )
    except ValueError as exc:
        segment = DANIEL_MOTIONS[evaluator.motion_id].segment
        logger.warning("Invalid %s evaluation request: %s", segment, exc)
        # The original forward-press API exposes its validation message.
        detail = str(exc) if forward_press else f"Invalid {segment} evaluation request"
        raise HTTPException(status_code=400, detail=detail) from exc
    except Exception as exc:
        segment = DANIEL_MOTIONS[evaluator.motion_id].segment
        logger.exception("Unexpected error while evaluating %s motion", segment)
        raise HTTPException(status_code=500, detail=f"Failed to evaluate {segment} motion") from exc

    # Response validation errors are server failures, not invalid client input.
    return response_model(
        motion_id=result.motion_id,
        state=result.state,
        accuracy=result.accuracy,
        feedback=result.feedback,
        tracking=result.tracking,
        frame_label=_resolve_daniel_response_frame_label(result),
        guidance_code=_resolve_daniel_response_guidance_code(result),
        guidance_text=_resolve_daniel_response_guidance_text(result),
        hold_duration_ms=result.hold_duration_ms,
        hold_completed=result.hold_completed,
        hold_last_timestamp_ms=result.hold_last_timestamp_ms,
        reference_hip_x=result.reference_hip_x,
        reference_hip_y=result.reference_hip_y,
        reference_scale=result.reference_scale,
        displayed_feedback_code=result.displayed_feedback_code,
        displayed_feedback_text=result.displayed_feedback_text,
        displayed_feedback_frames=result.displayed_feedback_frames,
        candidate_feedback_code=result.candidate_feedback_code,
        candidate_feedback_text=result.candidate_feedback_text,
        candidate_feedback_streak=result.candidate_feedback_streak,
        representative_feedback_totals=result.representative_feedback_totals or {},
        representative_feedback_code=result.representative_feedback_code,
        representative_feedback_text=result.representative_feedback_text,
        representative_feedback_frames=result.representative_feedback_frames,
        tts=build_feedback_tts_response(
            previous_displayed_code=payload.displayed_feedback_code,
            previous_displayed_text=payload.displayed_feedback_text,
            displayed_code=result.displayed_feedback_code,
            displayed_text=result.displayed_feedback_text,
        ),
        normalized_pose=to_motion_replay_pose_response(normalized),
        replay_metadata=_build_daniel_replay_metadata(result, payload.frame.timestamp_ms),
        features=feature_model.model_validate(features, from_attributes=True),
        **wrist_output,
    )


def evaluate_daniel_forward_press(
    payload: DanielForwardPressEvaluationRequest,
) -> DanielForwardPressEvaluationResponse:
    return _evaluate_daniel(
        payload,
        evaluator=daniel_forward_press_evaluator,
        extract_features=extract_daniel_forward_press_features,
        feature_model=DanielForwardPressFeaturesResponse,
        response_model=DanielForwardPressEvaluationResponse,
    )


def evaluate_daniel_forward_bend(
    payload: DanielForwardBendEvaluationRequest,
) -> DanielForwardBendEvaluationResponse:
    return _evaluate_daniel(
        payload,
        evaluator=daniel_forward_bend_evaluator,
        extract_features=extract_daniel_forward_bend_features,
        feature_model=DanielForwardBendFeaturesResponse,
        response_model=DanielForwardBendEvaluationResponse,
    )


def evaluate_daniel_upward_press(
    payload: DanielUpwardPressEvaluationRequest,
) -> DanielUpwardPressEvaluationResponse:
    return _evaluate_daniel(
        payload,
        evaluator=daniel_upward_press_evaluator,
        extract_features=extract_daniel_upward_press_features,
        feature_model=DanielUpwardPressFeaturesResponse,
        response_model=DanielUpwardPressEvaluationResponse,
    )


def evaluate_daniel_left_side_bend(
    payload: DanielLeftSideBendEvaluationRequest,
) -> DanielLeftSideBendEvaluationResponse:
    return _evaluate_daniel(
        payload,
        evaluator=daniel_left_side_bend_evaluator,
        extract_features=extract_daniel_left_side_bend_features,
        feature_model=DanielLeftSideBendFeaturesResponse,
        response_model=DanielLeftSideBendEvaluationResponse,
    )


def evaluate_daniel_right_side_bend(
    payload: DanielRightSideBendEvaluationRequest,
) -> DanielRightSideBendEvaluationResponse:
    return _evaluate_daniel(
        payload,
        evaluator=daniel_right_side_bend_evaluator,
        extract_features=extract_daniel_right_side_bend_features,
        feature_model=DanielRightSideBendFeaturesResponse,
        response_model=DanielRightSideBendEvaluationResponse,
    )


@dataclass(frozen=True)
class DanielMotion:
    segment: str
    name: str
    request_model: type[StretchHoldEvaluationRequestBase]
    handler: Callable[..., StretchHoldEvaluationResponseBase]


# The side-bend IDs and URL segments use different word orders.
DANIEL_MOTIONS: dict[DanielStretchMotionId, DanielMotion] = {
    "daniel_forward_press": DanielMotion(
        "daniel-forward-press", DANIEL_FORWARD_PRESS_MOTION_NAME,
        DanielForwardPressEvaluationRequest, evaluate_daniel_forward_press,
    ),
    "daniel_forward_bend": DanielMotion(
        "daniel-forward-bend", DANIEL_FORWARD_BEND_MOTION_NAME,
        DanielForwardBendEvaluationRequest, evaluate_daniel_forward_bend,
    ),
    "daniel_upward_press": DanielMotion(
        "daniel-upward-press", DANIEL_UPWARD_PRESS_MOTION_NAME,
        DanielUpwardPressEvaluationRequest, evaluate_daniel_upward_press,
    ),
    "daniel_side_bend_left": DanielMotion(
        "daniel-left-side-bend", DANIEL_LEFT_SIDE_BEND_MOTION_NAME,
        DanielLeftSideBendEvaluationRequest, evaluate_daniel_left_side_bend,
    ),
    "daniel_side_bend_right": DanielMotion(
        "daniel-right-side-bend", DANIEL_RIGHT_SIDE_BEND_MOTION_NAME,
        DanielRightSideBendEvaluationRequest, evaluate_daniel_right_side_bend,
    ),
}

for motion in DANIEL_MOTIONS.values():
    # FastAPI uses each typed handler's request and return types for OpenAPI.
    router.add_api_route(f"/{motion.segment}/evaluate", motion.handler, methods=["POST"])

_DANIEL_STRETCH_EVALUATION_SPECS = {
    motion_id: (motion.name, motion.request_model, motion.handler)
    for motion_id, motion in DANIEL_MOTIONS.items()
}


def _to_integrated_daniel_response(
    *,
    motion_name: str,
    normalized_pose: NormalizedPoseResponse | None,
    result: StretchHoldEvaluationResponseBase,
) -> DanielStretchEvaluationResponse:
    # Export only validated public fields. Reuse the 12-joint pose without a round trip.
    return DanielStretchEvaluationResponse(
        **result.model_dump(exclude={"normalized_pose"}),
        motion_name=motion_name,
        normalized_pose=normalized_pose,
    )


@router.post("/daniel/evaluate", response_model=DanielStretchEvaluationResponse)
def evaluate_daniel_stretch(payload: DanielStretchEvaluationRequest) -> DanielStretchEvaluationResponse:
    spec = _DANIEL_STRETCH_EVALUATION_SPECS.get(payload.motion_id)
    if spec is None:
        logger.warning("Invalid daniel stretch motion_id: %s", payload.motion_id)
        raise HTTPException(status_code=400, detail="Invalid daniel stretch motion_id")

    motion_name, request_model, handler = spec
    specific_payload = request_model.model_validate(payload.model_dump())
    result = handler(specific_payload)
    return _to_integrated_daniel_response(
        motion_name=motion_name,
        normalized_pose=result.normalized_pose,
        result=result,
    )
