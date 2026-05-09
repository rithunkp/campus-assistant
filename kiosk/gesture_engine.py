"""Gesture recognition engine based on MediaPipe Hands and OpenCV.

This module implements a rule-based gesture classifier for kiosk interaction.
The classifier is intentionally deterministic and does not require any model
training beyond MediaPipe's hand landmark detector.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from threading import Lock
from typing import Any, Callable, Deque, Optional

import math
import time

import cv2
import numpy as np

try:
    from mediapipe.python.solutions import hands, drawing_utils
except ImportError as exc:
    raise ImportError(
        "This project uses the MediaPipe Solutions Hands API, which is not "
        "available in the currently installed mediapipe build. Reinstall with "
        "'mediapipe==0.10.14' from requirements.txt and recreate the virtual environment."
    ) from exc


OPEN_PALM = "OPEN_PALM"
FIST = "FIST"
SWIPE_LEFT = "SWIPE_LEFT"
SWIPE_RIGHT = "SWIPE_RIGHT"
POINT_UP = "POINT_UP"
POINT_DOWN = "POINT_DOWN"
PEACE_SIGN = "PEACE_SIGN"
NO_GESTURE = "NO_GESTURE"

TIP_IDS = (4, 8, 12, 16, 20)
PIP_IDS = (3, 6, 10, 14, 18)
MCP_IDS = (2, 5, 9, 13, 17)


@dataclass(slots=True)
class GestureResult:
    """Stable gesture output emitted by the engine."""

    gesture_name: str
    confidence: float
    timestamp: float


class GestureEngine:
    """Capture webcam frames, classify gestures, and provide annotated output."""

    def __init__(
        self,
        camera_index: int = 0,
        frame_width: int = 640,
        frame_height: int = 480,
        stability_frames: int = 12,
        max_num_hands: int = 1,
        min_detection_confidence: float = 0.5,
        min_tracking_confidence: float = 0.5,
    ) -> None:
        """Initialise the MediaPipe pipeline and webcam capture."""
        self.camera_index = camera_index
        self.frame_width = frame_width
        self.frame_height = frame_height
        self.stability_frames = stability_frames
        self._hands = hands.Hands(
            static_image_mode=False,
            max_num_hands=max_num_hands,
            min_detection_confidence=min_detection_confidence,
            min_tracking_confidence=min_tracking_confidence,
        )
        self._capture = cv2.VideoCapture(camera_index)
        self._capture.set(cv2.CAP_PROP_FRAME_WIDTH, frame_width)
        self._capture.set(cv2.CAP_PROP_FRAME_HEIGHT, frame_height)
        if not self._capture.isOpened():
            raise RuntimeError(f"Unable to open webcam index {camera_index}.")

        self._candidate_gesture = NO_GESTURE
        self._candidate_frames = 0
        self._last_fired_gesture = NO_GESTURE
        self._latest_frame: Optional[np.ndarray] = None
        self._latest_result: Optional[GestureResult] = None
        self._frame_lock = Lock()
        # Keep a slightly longer motion trail so dynamic swipe gestures can
        # accumulate enough evidence across consecutive frames.
        self._motion_history: Deque[tuple[float, float, float]] = deque(maxlen=16)

    def close(self) -> None:
        """Release all native resources owned by the engine."""
        if self._capture.isOpened():
            self._capture.release()
        self._hands.close()

    def get_latest_frame(self) -> Optional[np.ndarray]:
        """Return a copy of the most recent annotated frame."""
        with self._frame_lock:
            return None if self._latest_frame is None else self._latest_frame.copy()

    def get_latest_result(self) -> Optional[GestureResult]:
        """Return the most recent stable gesture result."""
        return self._latest_result

    def process_next_frame(self) -> tuple[np.ndarray, Optional[GestureResult]]:
        """Read, classify, annotate, and return the next webcam frame."""
        ok, frame = self._capture.read()
        if not ok:
            raise RuntimeError("Webcam frame capture failed.")

        frame = cv2.flip(frame, 1)
        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        results = self._hands.process(rgb_frame)

        stable_result: Optional[GestureResult] = None
        label = NO_GESTURE
        confidence = 0.0

        if results.multi_hand_landmarks:
            hand_landmarks = results.multi_hand_landmarks[0]
            handedness = (
                results.multi_handedness[0].classification[0].label
                if results.multi_handedness
                else "Right"
            )
            label, confidence = self._classify_gesture(hand_landmarks, handedness)
            stable_result = self._update_stability(label, confidence)
            self._draw_landmarks(frame, hand_landmarks, label, confidence)
        else:
            self._motion_history.clear()
            self._candidate_gesture = NO_GESTURE
            self._candidate_frames = 0
            self._last_fired_gesture = NO_GESTURE
            self._draw_status(frame, NO_GESTURE, 0.0)

        with self._frame_lock:
            self._latest_frame = frame.copy()
        if stable_result is not None:
            self._latest_result = stable_result

        return frame, stable_result

    def run(
        self,
        on_gesture: Optional[Callable[[GestureResult], None]] = None,
        stop_flag: Optional[Callable[[], bool]] = None,
    ) -> None:
        """Run the capture loop until a stop function returns True."""
        while True:
            if stop_flag is not None and stop_flag():
                break
            _, result = self.process_next_frame()
            if result is not None and on_gesture is not None:
                on_gesture(result)

    def _classify_gesture(
        self,
        hand_landmarks: Any,
        handedness: str,
    ) -> tuple[str, float]:
        """Classify a raw per-frame hand pose into one of the supported gestures."""
        points = hand_landmarks.landmark
        finger_states = self._finger_states(points, handedness)
        palm_center = self._palm_center(points)
        now = time.time()
        self._motion_history.append((palm_center[0], palm_center[1], now))

        swipe_gesture, swipe_confidence = self._detect_swipe(points, finger_states)
        if swipe_gesture != NO_GESTURE:
            return swipe_gesture, swipe_confidence

        extended_count = sum(finger_states.values())
        if extended_count == 0:
            return FIST, 0.95

        if all(finger_states.values()):
            spread = self._finger_spread(points)
            return OPEN_PALM, min(0.75 + spread, 0.99)

        index_only = (
            finger_states["index"]
            and not finger_states["middle"]
            and not finger_states["ring"]
            and not finger_states["pinky"]
        )
        if index_only:
            index_tip = points[8]
            index_pip = points[6]
            horizontal_offset = abs(index_tip.x - index_pip.x)
            vertical_delta = index_tip.y - index_pip.y
            if horizontal_offset < 0.14:
                if vertical_delta < -0.025:
                    confidence = min(0.82 + abs(vertical_delta), 0.96)
                    return POINT_UP, confidence
                if vertical_delta > 0.025:
                    confidence = min(0.82 + abs(vertical_delta), 0.96)
                    return POINT_DOWN, confidence

        peace_sign = (
            finger_states["index"]
            and finger_states["middle"]
            and not finger_states["ring"]
            and not finger_states["pinky"]
        )
        if peace_sign:
            separation = self._distance(points[8], points[12])
            confidence = min(0.75 + separation * 2.0, 0.97)
            return PEACE_SIGN, confidence

        return NO_GESTURE, 0.0

    def _finger_states(
        self,
        points: list[Any],
        handedness: str,
    ) -> dict[str, bool]:
        """Estimate whether each finger is extended using joint geometry."""
        wrist = points[0]
        states = {
            "thumb": False,
            "index": False,
            "middle": False,
            "ring": False,
            "pinky": False,
        }

        thumb_tip = points[4]
        thumb_ip = points[3]
        thumb_mcp = points[2]
        thumb_axis = abs(thumb_tip.x - thumb_mcp.x)
        thumb_depth = self._distance(thumb_tip, wrist)
        thumb_reference = self._distance(thumb_ip, wrist)
        thumb_openness = abs(thumb_tip.x - thumb_ip.x)
        states["thumb"] = thumb_axis > 0.04 and thumb_openness > 0.02 and thumb_depth > thumb_reference

        finger_mapping = {
            "index": (8, 6, 5),
            "middle": (12, 10, 9),
            "ring": (16, 14, 13),
            "pinky": (20, 18, 17),
        }
        for name, (tip_id, pip_id, mcp_id) in finger_mapping.items():
            tip = points[tip_id]
            pip = points[pip_id]
            mcp = points[mcp_id]
            tip_to_mcp = self._distance(tip, mcp)
            pip_to_mcp = self._distance(pip, mcp)
            wrist_gain = self._distance(tip, wrist) - self._distance(pip, wrist)
            # Use length and straightness rather than only "tip above pip" so
            # the index finger can still be recognized when deliberately pointed
            # downward.
            states[name] = tip_to_mcp > pip_to_mcp + 0.03 and wrist_gain > 0.015

        return states

    def _detect_swipe(
        self,
        points: list[Any],
        finger_states: dict[str, bool],
    ) -> tuple[str, float]:
        """Detect horizontal swipes using short-term palm movement history."""
        if len(self._motion_history) < 6:
            return NO_GESTURE, 0.0

        # Requiring at least a partially open hand reduces false positives while
        # still allowing natural swipes that do not perfectly extend all fingers.
        extended_non_thumb = sum(1 for key in ("index", "middle", "ring", "pinky") if finger_states[key])
        if extended_non_thumb < 2:
            return NO_GESTURE, 0.0

        start_x, start_y, start_ts = self._motion_history[0]
        mid_x, mid_y, _ = self._motion_history[len(self._motion_history) // 2]
        end_x, end_y, end_ts = self._motion_history[-1]
        duration = max(end_ts - start_ts, 1e-6)
        dx = end_x - start_x
        dy = end_y - start_y
        velocity = abs(dx) / duration
        monotonic_motion = (mid_x - start_x) * (end_x - mid_x)

        if abs(dx) < 0.10 or abs(dx) < abs(dy) * 1.2 or velocity < 0.22 or monotonic_motion < 0:
            return NO_GESTURE, 0.0

        gesture = SWIPE_RIGHT if dx > 0 else SWIPE_LEFT
        confidence = min(0.72 + abs(dx) * 1.3, 0.98)
        return gesture, confidence

    def _update_stability(self, gesture_name: str, confidence: float) -> Optional[GestureResult]:
        """Apply a consecutive-frame stability filter before emitting a result."""
        if gesture_name == NO_GESTURE:
            self._candidate_gesture = NO_GESTURE
            self._candidate_frames = 0
            self._last_fired_gesture = NO_GESTURE
            return None

        if gesture_name == self._candidate_gesture:
            self._candidate_frames += 1
        else:
            self._candidate_gesture = gesture_name
            self._candidate_frames = 1

        required_frames = self._required_frames(gesture_name)
        if self._candidate_frames >= required_frames and gesture_name != self._last_fired_gesture:
            self._last_fired_gesture = gesture_name
            return GestureResult(
                gesture_name=gesture_name,
                confidence=confidence,
                timestamp=time.time(),
            )

        return None

    def _required_frames(self, gesture_name: str) -> int:
        """Return the stability threshold for each gesture class."""
        if gesture_name in (SWIPE_LEFT, SWIPE_RIGHT):
            # Swipes are dynamic gestures and should not require a full static
            # hold to feel responsive.
            return max(6, self.stability_frames // 2)
        return self.stability_frames

    def _draw_landmarks(
        self,
        frame: np.ndarray,
        hand_landmarks: Any,
        gesture_name: str,
        confidence: float,
    ) -> None:
        """Render MediaPipe landmarks and a status label on the frame."""
        drawing_utils.draw_landmarks(
            frame,
            hand_landmarks,
            hands.HAND_CONNECTIONS,
            drawing_utils.DrawingSpec(color=(64, 255, 128), thickness=2, circle_radius=3),
            drawing_utils.DrawingSpec(color=(0, 128, 255), thickness=2, circle_radius=2),
        )
        self._draw_status(frame, gesture_name, confidence)

    def _draw_status(self, frame: np.ndarray, gesture_name: str, confidence: float) -> None:
        """Draw the current classifier label on top of the webcam feed."""
        label = f"{gesture_name} ({confidence:.2f})"
        cv2.rectangle(frame, (10, 10), (340, 60), (20, 20, 20), -1)
        cv2.putText(frame, label, (20, 45), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (255, 255, 255), 2, cv2.LINE_AA)

    @staticmethod
    def _distance(
        a: Any,
        b: Any,
    ) -> float:
        """Return Euclidean distance between two landmarks in normalized space."""
        return math.sqrt((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2)

    @staticmethod
    def _palm_center(
        points: list[Any],
    ) -> tuple[float, float]:
        """Compute a stable palm center from wrist and MCP joints."""
        indices = (0, 5, 9, 13, 17)
        x = sum(points[i].x for i in indices) / len(indices)
        y = sum(points[i].y for i in indices) / len(indices)
        return x, y

    @staticmethod
    def _finger_spread(
        points: list[Any],
    ) -> float:
        """Estimate how spread the fingers are for open-palm confidence scoring."""
        distances = [
            GestureEngine._distance(points[8], points[12]),
            GestureEngine._distance(points[12], points[16]),
            GestureEngine._distance(points[16], points[20]),
        ]
        return max(sum(distances) / len(distances), 0.0)


def _main() -> None:
    """Run a standalone preview window for gesture-engine validation."""
    engine = GestureEngine()
    try:
        while True:
            frame, result = engine.process_next_frame()
            if result is not None:
                print(
                    f"[{time.strftime('%H:%M:%S')}] "
                    f"{result.gesture_name} confidence={result.confidence:.2f}"
                )
            cv2.imshow("Gesture Engine Test", frame)
            key = cv2.waitKey(1) & 0xFF
            if key in (27, ord("q")):
                break
    finally:
        engine.close()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    _main()
