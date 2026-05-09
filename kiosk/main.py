"""Application entry point for the smart campus gesture-controlled kiosk."""

from __future__ import annotations

import argparse
import json
import logging
import queue
import signal
import threading
import time

from pathlib import Path
from typing import Any

from kiosk.campus_state import CampusState
from kiosk.gesture_engine import GestureEngine, GestureResult
from kiosk.mqtt_client import FacultyRequestMessage, MQTTClient, OccupancyMessage
from kiosk.ui import KioskUI


LOGGER = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments for the kiosk process."""
    parser = argparse.ArgumentParser(description="Gesture-Controlled Smart Campus Assistance System")
    parser.add_argument("--broker", required=True, help="MQTT broker hostname or IP address")
    parser.add_argument("--broker-port", type=int, default=1883, help="MQTT broker port")
    parser.add_argument("--room-layout", required=True, help="Path to the room-layout JSON file")
    parser.add_argument("--faculty-layout", required=True, help="Path to the faculty-layout JSON file")
    parser.add_argument("--accessibility", action="store_true", help="Start the UI with accessibility mode enabled")
    return parser.parse_args()


def load_layout(path: str, key: str) -> list[dict[str, Any]]:
    """Load a list-shaped layout from a JSON file."""
    file_path = Path(path)
    with file_path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and key in payload and isinstance(payload[key], list):
        return payload[key]
    raise ValueError(f"Layout file '{file_path}' must contain either a list or a top-level '{key}' list.")


def main() -> None:
    """Start all kiosk subsystems and keep them running until shutdown."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = parse_args()
    stop_event = threading.Event()

    room_layout = load_layout(args.room_layout, "rooms")
    faculty_layout = load_layout(args.faculty_layout, "faculty")

    state = CampusState()
    state.configure_rooms(room_layout)
    state.configure_faculty(faculty_layout)

    gesture_engine = GestureEngine()
    mqtt_client = MQTTClient()
    ui = KioskUI(
        room_layout=room_layout,
        faculty_layout=faculty_layout,
        accessibility_enabled=args.accessibility,
    )

    def request_shutdown(signum: int, frame: object) -> None:
        """Signal all background threads to stop."""
        LOGGER.info("Shutdown requested via signal %s", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, request_shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, request_shutdown)

    def on_gesture(result: GestureResult) -> None:
        """Forward stable gestures and the latest frame into the UI."""
        ui.push_gesture(result)
        ui.update_webcam_frame(gesture_engine.get_latest_frame())

    def gesture_loop() -> None:
        """Run the webcam processing loop."""
        try:
            gesture_engine.run(on_gesture=on_gesture, stop_flag=stop_event.is_set)
        except Exception:
            LOGGER.exception("Gesture engine failed.")
            stop_event.set()

    def push_state_loop() -> None:
        """Send periodic state snapshots to the UI."""
        while not stop_event.is_set():
            ui.push_state_snapshot(state.snapshot())
            latest_frame = gesture_engine.get_latest_frame()
            if latest_frame is not None:
                ui.update_webcam_frame(latest_frame)
            time.sleep(0.5)

    def action_loop() -> None:
        """Publish UI-originated actions to MQTT topics."""
        while not stop_event.is_set():
            try:
                action = ui.action_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if action.get("type") == "faculty_request":
                message = FacultyRequestMessage(
                    faculty_id=str(action["faculty_id"]),
                    student_msg=str(action["student_msg"]),
                    ts=int(action["ts"]),
                )
                topic = f"campus/faculty/{message.faculty_id}/request"
                mqtt_client.publish(topic, message)
                state.update_faculty_status(message.faculty_id, "BUSY")

    def occupancy_callback(topic: str, payload: dict[str, Any]) -> None:
        """Update room occupancy from MQTT classroom messages."""
        message = OccupancyMessage(
            room_id=str(payload["room_id"]),
            count=int(payload["count"]),
            ts=int(payload["ts"]),
        )
        state.update_room(message.room_id, message.count)

    def faculty_status_callback(topic: str, payload: dict[str, Any]) -> None:
        """Update faculty status from MQTT status or ack messages."""
        faculty_id = str(payload.get("faculty_id", topic.split("/")[-2]))
        status = str(payload.get("status", "AVAILABLE")).upper()
        if topic.endswith("/ack"):
            status = "AVAILABLE"
        state.update_faculty_status(faculty_id, "BUSY" if status == "BUSY" else "AVAILABLE")

    mqtt_client.connect(args.broker, args.broker_port)
    mqtt_client.subscribe("campus/classroom/+/occupancy", occupancy_callback)
    mqtt_client.subscribe("campus/faculty/+/status", faculty_status_callback)
    mqtt_client.subscribe("campus/faculty/+/ack", faculty_status_callback)

    threads = [
        threading.Thread(target=gesture_loop, daemon=True, name="gesture-loop"),
        threading.Thread(target=push_state_loop, daemon=True, name="state-loop"),
        threading.Thread(target=action_loop, daemon=True, name="action-loop"),
    ]
    for thread in threads:
        thread.start()

    try:
        ui.run(stop_event)
    finally:
        stop_event.set()
        mqtt_client.close()
        gesture_engine.close()
        for thread in threads:
            thread.join(timeout=2.0)


if __name__ == "__main__":
    main()
