"""Application entry point for the smart campus gesture-controlled kiosk."""

from __future__ import annotations

import argparse
import json
import logging
import queue
import random
import signal
import threading
import time
from pathlib import Path
from typing import Any

from kiosk.campus_state import CampusState
from kiosk.gesture_engine import GestureEngine, GestureResult, PointerResult
from kiosk.mqtt_client import FacultyRequestMessage, MQTTClient, OccupancyMessage
from kiosk.route_server import RouteServer
from kiosk.ui import KioskUI

LOGGER = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Gesture-Controlled Smart Campus Assistance System")
    parser.add_argument("--broker", default="127.0.0.1", help="MQTT broker hostname or IP address")
    parser.add_argument("--broker-port", type=int, default=1883, help="MQTT broker port")
    parser.add_argument("--room-layout", default="room_layout.json", help="Path to the room-layout JSON file")
    parser.add_argument("--faculty-layout", default="faculty_layout.json", help="Path to the faculty-layout JSON file")
    parser.add_argument("--accessibility", action="store_true", help="Start with text-to-speech enabled")
    parser.add_argument("--simulator", action="store_true", help="Run demo simulator updates when hardware is absent")
    parser.add_argument("--no-gesture", action="store_true", help="Disable webcam gestures and use mouse/keyboard only")
    parser.add_argument("--fullscreen", action="store_true", help="Open kiosk in fullscreen mode")
    parser.add_argument("--window-width", type=int, default=0, help="Optional kiosk window width; defaults to fitting the display")
    parser.add_argument("--window-height", type=int, default=0, help="Optional kiosk window height; defaults to fitting the display")
    parser.add_argument("--route-port", type=int, default=8080, help="Phone route handoff HTTP port")
    return parser.parse_args()


def load_layout(path: str, key: str) -> list[dict[str, Any]]:
    file_path = Path(path)
    with file_path.open("r", encoding="utf-8-sig") as handle:
        payload = json.load(handle)
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and key in payload and isinstance(payload[key], list):
        return payload[key]
    raise ValueError(f"Layout file '{file_path}' must contain either a list or a top-level '{key}' list.")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = parse_args()
    stop_event = threading.Event()
    hardware = {"mqtt_connected": False, "last_classroom_update": 0.0, "last_faculty_ack": 0.0, "simulator": args.simulator, "message": "Starting kiosk"}
    faculty_request_deadlines: dict[str, float] = {}
    faculty_request_lock = threading.Lock()

    room_layout = load_layout(args.room_layout, "rooms")
    faculty_layout = load_layout(args.faculty_layout, "faculty")

    state = CampusState()
    state.configure_rooms(room_layout)
    state.configure_faculty(faculty_layout)

    route_server = RouteServer(state.snapshot, port=args.route_port, faculty_status_updater=state.update_faculty_status)
    route_server.start()

    ui = KioskUI(
        room_layout=room_layout,
        faculty_layout=faculty_layout,
        accessibility_enabled=args.accessibility,
        route_base_url=route_server.base_url,
        simulator_enabled=args.simulator,
        fullscreen=args.fullscreen,
        width=args.window_width,
        height=args.window_height,
    )

    gesture_engine: GestureEngine | None = None
    if not args.no_gesture:
        try:
            gesture_engine = GestureEngine()
            hardware["message"] = "Camera gesture engine active"
        except Exception as exc:
            LOGGER.exception("Gesture engine disabled: %s", exc)
            hardware["message"] = "Camera unavailable; mouse and keyboard backup active"

    mqtt_client: MQTTClient | None = None
    try:
        mqtt_client = MQTTClient()
        mqtt_client.connect(args.broker, args.broker_port)
        hardware["mqtt_connected"] = True
        hardware["message"] = f"Connected to MQTT broker {args.broker}:{args.broker_port}"
    except Exception as exc:
        LOGGER.exception("MQTT unavailable: %s", exc)
        hardware["mqtt_connected"] = False
        hardware["simulator"] = True
        hardware["message"] = "MQTT offline; simulator fallback enabled"

    def request_shutdown(signum: int, frame: object) -> None:
        LOGGER.info("Shutdown requested via signal %s", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, request_shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, request_shutdown)

    def on_gesture(result: GestureResult) -> None:
        ui.push_gesture(result)
        if gesture_engine is not None:
            ui.update_webcam_frame(gesture_engine.get_latest_frame())

    def on_pointer(pointer: PointerResult) -> None:
        ui.push_pointer(pointer)

    def gesture_loop() -> None:
        if gesture_engine is None:
            return
        try:
            gesture_engine.run(on_gesture=on_gesture, on_pointer=on_pointer, stop_flag=stop_event.is_set)
        except Exception:
            LOGGER.exception("Gesture engine failed.")
            hardware["message"] = "Gesture engine failed; mouse backup remains active"

    def push_state_loop() -> None:
        while not stop_event.is_set():
            ui.push_state_snapshot(state.snapshot())
            ui.update_hardware_status(
                mqtt_connected=bool(hardware["mqtt_connected"]),
                last_classroom_update=float(hardware["last_classroom_update"]),
                last_faculty_ack=float(hardware["last_faculty_ack"]),
                simulator_enabled=bool(hardware["simulator"]),
                message=str(hardware["message"]),
            )
            if gesture_engine is not None:
                ui.update_webcam_frame(gesture_engine.get_latest_frame())
            time.sleep(0.35)

    def action_loop() -> None:
        nonlocal mqtt_client
        while not stop_event.is_set():
            try:
                action = ui.action_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if action.get("type") == "toggle_simulator":
                hardware["simulator"] = not bool(hardware["simulator"])
                hardware["message"] = "Simulator enabled" if hardware["simulator"] else "Simulator disabled"
            elif action.get("type") == "faculty_request":
                message = FacultyRequestMessage(faculty_id=str(action["faculty_id"]), student_msg=str(action["student_msg"]), ts=int(action["ts"]))
                state.update_faculty_status(message.faculty_id, "BUSY")
                route_server.record_faculty_request(message.faculty_id, message.student_msg, message.ts)
                with faculty_request_lock:
                    faculty_request_deadlines[message.faculty_id] = time.time() + 7.0
                if mqtt_client is not None and hardware["mqtt_connected"]:
                    try:
                        mqtt_client.publish(f"campus/faculty/{message.faculty_id}/request", message)
                        hardware["message"] = f"Faculty request sent to {message.faculty_id}; phone page: {route_server.faculty_url(message.faculty_id)}"
                    except Exception as exc:
                        hardware["message"] = f"Faculty publish failed: {exc}"
                        state.update_faculty_status(message.faculty_id, "AVAILABLE")
                        with faculty_request_lock:
                            faculty_request_deadlines.pop(message.faculty_id, None)
                else:
                    hardware["message"] = "Faculty request queued locally; MQTT is offline"

    def simulator_loop() -> None:
        tick = 0
        room_ids = [str(r["room_id"]) for r in room_layout]
        faculty_ids = [str(f["faculty_id"]) for f in faculty_layout]
        while not stop_event.is_set():
            if hardware["simulator"] and room_ids:
                rid = room_ids[tick % len(room_ids)]
                room = state.snapshot()["rooms"].get(rid, {})
                capacity = int(room.get("capacity", 30))
                base = int(room.get("occupancy_count", 0))
                state.update_room(rid, max(0, min(capacity, base + random.choice([-2, -1, 0, 1, 2]))))
                hardware["last_classroom_update"] = time.time()
                if faculty_ids and tick % 8 == 0:
                    fid = faculty_ids[(tick // 8) % len(faculty_ids)]
                    with faculty_request_lock:
                        request_pending = fid in faculty_request_deadlines
                    if not request_pending:
                        state.update_faculty_status(fid, "BUSY" if tick % 16 == 0 else "AVAILABLE")
                tick += 1
            time.sleep(2.0)

    def faculty_timeout_loop() -> None:
        while not stop_event.is_set():
            now = time.time()
            with faculty_request_lock:
                expired = [faculty_id for faculty_id, deadline in faculty_request_deadlines.items() if now >= deadline]
                for faculty_id in expired:
                    faculty_request_deadlines.pop(faculty_id, None)
            for faculty_id in expired:
                state.update_faculty_status(faculty_id, "AVAILABLE")
                hardware["message"] = f"Faculty request timed out for {faculty_id}; returning to available"
            time.sleep(0.25)

    def occupancy_callback(topic: str, payload: dict[str, Any]) -> None:
        try:
            message = OccupancyMessage(room_id=str(payload["room_id"]), count=int(payload["count"]), ts=int(payload.get("ts", time.time() * 1000)))
        except (KeyError, TypeError, ValueError):
            LOGGER.warning("Dropping malformed occupancy payload on %s: %r", topic, payload)
            return
        state.update_room(message.room_id, message.count)
        hardware["last_classroom_update"] = time.time()

    def faculty_status_callback(topic: str, payload: dict[str, Any]) -> None:
        faculty_id = str(payload.get("faculty_id", topic.split("/")[-2]))
        status = "AVAILABLE" if topic.endswith("/ack") else str(payload.get("status", "AVAILABLE")).upper()
        state.update_faculty_status(faculty_id, "BUSY" if status == "BUSY" else "AVAILABLE")
        if topic.endswith("/ack"):
            with faculty_request_lock:
                faculty_request_deadlines.pop(faculty_id, None)
            hardware["last_faculty_ack"] = time.time()
            hardware["message"] = f"Faculty acknowledgement received from {faculty_id}"

    if mqtt_client is not None and hardware["mqtt_connected"]:
        mqtt_client.subscribe("campus/classroom/+/occupancy", occupancy_callback)
        mqtt_client.subscribe("campus/faculty/+/status", faculty_status_callback)
        mqtt_client.subscribe("campus/faculty/+/ack", faculty_status_callback)

    threads = [
        threading.Thread(target=gesture_loop, daemon=True, name="gesture-loop"),
        threading.Thread(target=push_state_loop, daemon=True, name="state-loop"),
        threading.Thread(target=action_loop, daemon=True, name="action-loop"),
        threading.Thread(target=simulator_loop, daemon=True, name="simulator-loop"),
        threading.Thread(target=faculty_timeout_loop, daemon=True, name="faculty-timeout-loop"),
    ]
    for thread in threads:
        thread.start()

    try:
        ui.run(stop_event)
    finally:
        stop_event.set()
        if mqtt_client is not None:
            mqtt_client.close()
        if gesture_engine is not None:
            gesture_engine.close()
        route_server.close()
        for thread in threads:
            thread.join(timeout=2.0)


if __name__ == "__main__":
    main()

