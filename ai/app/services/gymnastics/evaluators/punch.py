"""Observation requirements shared by the two alternating punch evaluators."""

from dataclasses import replace

from app.services.gymnastics.constants import LEFT_WRIST, RIGHT_WRIST
from app.services.gymnastics.types import NormalizedPoseFrame


def with_wrist_tracking(frame: NormalizedPoseFrame) -> NormalizedPoseFrame:
    # Dominance compares both wrists. A missing point would otherwise become
    # zero in the features, faking a return or a lead for the other hand.
    if frame.tracking == "tracking_ok" and (
        LEFT_WRIST not in frame.landmarks or RIGHT_WRIST not in frame.landmarks
    ):
        return replace(frame, tracking="tracking_low")
    return frame
