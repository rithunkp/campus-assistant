"""Gesture recognition engine based on MediaPipe Hands and OpenCV."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from threading import Lock
from typing import Any, Callable, Deque, Optional

import math
import time

try:
    import cv2
except ImportError as exc:
    cv2 = None
    _CV2_IMPORT_ERROR = exc
else:
    _CV2_IMPORT_ERROR = None
try:
    import numpy as np
except ImportError:
    np = None

try:
    from mediapipe.python.solutions import drawing_utils, hands
except ImportError as exc:
    drawing_utils = None
    hands = None
    _MEDIAPIPE_IMPORT_ERROR = exc
else:
    _MEDIAPIPE_IMPORT_ERROR = None


OPEN_PALM = "OPEN_PALM"
FIST = "FIST"
SWIPE_LEFT = "SWIPE_LEFT"
SWIPE_RIGHT = "SWIPE_RIGHT"
POINT_UP = "POINT_UP"
POINT_DOWN = "POINT_DOWN"
PEACE_SIGN = "PEACE_SIGN"
PINCH_SELECT = "PINCH_SELECT"
NO_GESTURE = "NO_GESTURE"


@dataclass(slots=True)
class GestureResult:
    """Stable gesture output emitted by the engine."""

    gesture_name: str
    confidence: float
    timestamp: float


@dataclass(slots=True)
class PointerResult:
    """Continuous fingertip pointer state for kiosk cursor control."""

    x: float
    y: float
    pinching: bool
    just_pinched: bool
    present: bool
    timestamp: float


class GestureEngine:
    """Capture webcam frames, classify gestures, and provide annotated output."""

    def __init__(
        self,
        camera_index: int = 0,
        frame_width: int = 640,
        frame_height: int = 480,
        stability_frames: int = 22,
        max_num_hands: int = 1,
        min_detection_confidence: float = 0.5,
        min_tracking_confidence: float = 0.5,
    ) -> None:
        """Initialise the MediaPipe pipeline and webcam capture."""
        if cv2 is None:
            raise ImportError(
                "Camera gestures require OpenCV. Install requirements.txt, or run the kiosk with --no-gesture."
            ) from _CV2_IMPORT_ERROR
        if hands is None:
            raise ImportError(
                "Camera gestures require MediaPipe. Use Python 3.10 or 3.11, then install "
                "requirements.txt. You can still run the kiosk with --no-gesture."
            ) from _MEDIAPIPE_IMPORT_ERROR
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
        self._latest_pointer = PointerResult(0.5, 0.5, False, False, False, time.time())
        self._was_pinching = False
        self._frame_lock = Lock()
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

    def get_latest_pointer(self) -> PointerResult:
        """Return the latest fingertip pointer state."""
        with self._frame_lock:
            return self._latest_pointer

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
            pointer = self._update_pointer(hand_landmarks)
            stable_result = self._update_stability(label, confidence)
            if pointer.just_pinched:
                stable_result = GestureResult(PINCH_SELECT, 0.99, pointer.timestamp)
            self._draw_landmarks(frame, hand_landmarks, label, confidence)
            self._draw_pointer_status(frame, pointer)
        else:
            self._motion_history.clear()
            self._candidate_gesture = NO_GESTURE
            self._candidate_frames = 0
            self._last_fired_gesture = NO_GESTURE
            self._was_pinching = False
            with self._frame_lock:
                self._latest_pointer = PointerResult(
                    self._latest_pointer.x,
                    self._latest_pointer.y,
                    False,
                    False,
                    False,
                    time.time(),
                )
            self._draw_status(frame, NO_GESTURE, 0.0)

        with self._frame_lock:
            self._latest_frame = frame.copy()
        if stable_result is not None:
            self._latest_result = stable_result

        return frame, stable_result

    def run(
        self,
        on_gesture: Optional[Callable[[GestureResult], None]] = None,
        on_pointer: Optional[Callable[[PointerResult], None]] = None,
        stop_flag: Optional[Callable[[], bool]] = None,
    ) -> None:
        """Run the capture loop until a stop function returns True."""
        while True:
            if stop_flag is not None and stop_flag():
                break
            _, result = self.process_next_frame()
            if on_pointer is not None:
                on_pointer(self.get_latest_pointer())
            if result is not None and on_gesture is not None:
                on_gesture(result)

    def _update_pointer(self, hand_landmarks: Any) -> PointerResult:
        """Track index fingertip and detect thumb-index pinch transitions."""
        points = hand_landmarks.landmark
        index_tip = points[8]
        thumb_tip = points[4]
        pinch_distance = self._distance(index_tip, thumb_tip)
        pinching = pinch_distance < 0.045
        if self._was_pinching and pinch_distance < 0.075:
            pinching = True
        just_pinched = pinching and not self._was_pinching
        self._was_pinching = pinching
        pointer = PointerResult(
            x=max(0.0, min(1.0, index_tip.x)),
            y=max(0.0, min(1.0, index_tip.y)),
            pinching=pinching,
            just_pinched=just_pinched,
            present=True,
            timestamp=time.time(),
        )
        with self._frame_lock:
            self._latest_pointer = pointer
        return pointer

    def _classify_gesture(self, hand_landmarks: Any, handedness: str) -> tuple[str, float]:
        """Classify a raw per-frame hand pose into one supported gesture."""
        points = hand_landmarks.landmark
        finger_states = self._finger_states(points, handedness)
        palm_center = self._palm_center(points)
        self._motion_history.append((palm_center[0], palm_center[1], time.time()))

        swipe_gesture, swipe_confidence = self._detect_swipe(finger_states)
        if swipe_gesture != NO_GESTURE:
            return swipe_gesture, swipe_confidence

        extended_count = sum(finger_states.values())
        if extended_count == 0:
            return FIST, 0.95

        if all(finger_states.values()):
            spread = self._finger_spread(points)
            return OPEN_PALM, min(0.75 + spread, 0.99)

        return NO_GESTURE, 0.0

    def _finger_states(self, points: list[Any], handedness: str) -> dict[str, bool]:
        """Estimate whether each finger is extended using joint geometry."""
        wrist = points[0]
        states = {"thumb": False, "index": False, "middle": False, "ring": False, "pinky": False}

        thumb_tip = points[4]
        thumb_ip = points[3]
        thumb_mcp = points[2]
        thumb_axis = abs(thumb_tip.x - thumb_mcp.x)
        thumb_depth = self._distance(thumb_tip, wrist)
        thumb_reference = self._distance(thumb_ip, wrist)
        thumb_openness = abs(thumb_tip.x - thumb_ip.x)
        states["thumb"] = thumb_axis > 0.04 and thumb_openness > 0.02 and thumb_depth > thumb_reference

        for name, (tip_id, pip_id, mcp_id) in {
            "index": (8, 6, 5),
            "middle": (12, 10, 9),
            "ring": (16, 14, 13),
            "pinky": (20, 18, 17),
        }.items():
            tip = points[tip_id]
            pip = points[pip_id]
            mcp = points[mcp_id]
            tip_to_mcp = self._distance(tip, mcp)
            pip_to_mcp = self._distance(pip, mcp)
            wrist_gain = self._distance(tip, wrist) - self._distance(pip, wrist)
            states[name] = tip_to_mcp > pip_to_mcp + 0.03 and wrist_gain > 0.015

        return states

    def _detect_swipe(self, finger_states: dict[str, bool]) -> tuple[str, float]:
        """Detect horizontal swipes using short-term palm movement history."""
        if len(self._motion_history) < 6:
            return NO_GESTURE, 0.0
        extended_non_thumb = sum(1 for key in ("index", "middle", "ring", "pinky") if finger_states[key])
        if extended_non_thumb < 2:
            return NO_GESTURE, 0.0

        start_x, start_y, start_ts = self._motion_history[0]
        mid_x, _, _ = self._motion_history[len(self._motion_history) // 2]
        end_x, end_y, end_ts = self._motion_history[-1]
        duration = max(end_ts - start_ts, 1e-6)
        dx = end_x - start_x
        dy = end_y - start_y
        velocity = abs(dx) / duration
        monotonic_motion = (mid_x - start_x) * (end_x - mid_x)

        if abs(dx) < 0.10 or abs(dx) < abs(dy) * 1.2 or velocity < 0.22 or monotonic_motion < 0:
            return NO_GESTURE, 0.0
        return (SWIPE_RIGHT if dx > 0 else SWIPE_LEFT), min(0.72 + abs(dx) * 1.3, 0.98)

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

        required_frames = max(10, self.stability_frames // 2) if gesture_name in (SWIPE_LEFT, SWIPE_RIGHT) else self.stability_frames
        if self._candidate_frames >= required_frames and gesture_name != self._last_fired_gesture:
            self._last_fired_gesture = gesture_name
            return GestureResult(gesture_name, confidence, time.time())
        return None

    def _draw_landmarks(self, frame: np.ndarray, hand_landmarks: Any, gesture_name: str, confidence: float) -> None:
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
        cv2.rectangle(frame, (10, 10), (360, 60), (20, 20, 20), -1)
        cv2.putText(frame, label, (20, 45), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2, cv2.LINE_AA)

    def _draw_pointer_status(self, frame: np.ndarray, pointer: PointerResult) -> None:
        """Draw pointer/pinch state onto the camera preview."""
        h, w = frame.shape[:2]
        cx = int(pointer.x * w)
        cy = int(pointer.y * h)
        color = (0, 255, 255) if pointer.pinching else (255, 210, 80)
        cv2.circle(frame, (cx, cy), 10, color, 2)
        if pointer.just_pinched:
            cv2.circle(frame, (cx, cy), 22, (0, 255, 255), 3)

    @staticmethod
    def _distance(a: Any, b: Any) -> float:
        """Return Euclidean distance between two landmarks in normalized space."""
        return math.sqrt((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2)

    @staticmethod
    def _palm_center(points: list[Any]) -> tuple[float, float]:
        """Compute a stable palm center from wrist and MCP joints."""
        indices = (0, 5, 9, 13, 17)
        return sum(points[i].x for i in indices) / len(indices), sum(points[i].y for i in indices) / len(indices)

    @staticmethod
    def _finger_spread(points: list[Any]) -> float:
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
            pointer = engine.get_latest_pointer()
            if result is not None:
                print(f"[{time.strftime('%H:%M:%S')}] {result.gesture_name} confidence={result.confidence:.2f}")
            if pointer.just_pinched:
                print(f"[{time.strftime('%H:%M:%S')}] PINCH at {pointer.x:.2f},{pointer.y:.2f}")
            cv2.imshow("Gesture Engine Test", frame)
            key = cv2.waitKey(1) & 0xFF
            if key in (27, ord("q")):
                break
    finally:
        engine.close()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    _main()
