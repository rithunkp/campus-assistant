# Gesture-Controlled Smart Campus Assistance System - Complete Project Report

Generated on: 2026-05-06  
Workspace: `C:\Rithun\Github\Clg-Assistant`  
Repository status: this folder is not currently a Git repository; `git status` fails with `fatal: not a git repository`.

## 1. Executive Summary

This project implements a gesture-controlled smart campus assistance kiosk and two ESP32-based IoT node roles.

The kiosk is a Python 3.10+ desktop application that uses:

- OpenCV for webcam capture and frame conversion.
- MediaPipe Hands for hand landmark detection.
- A deterministic rule-based gesture classifier for kiosk navigation.
- Pygame for a 1920x1080 kiosk interface.
- Paho MQTT for live communication with ESP32 devices.
- pyttsx3 for text-to-speech accessibility output.

The ESP32 nodes are MicroPython scripts:

- `esp32/classroom_node.py` counts classroom occupancy using entry and exit IR sensors and publishes updates to MQTT.
- `esp32/faculty_node.py` listens for faculty meeting requests and activates an LED and buzzer notification panel.

The system goal is to provide touch-free campus navigation, live classroom availability, faculty availability display, and faculty meeting request notifications.

## 2. Project Structure

```text
C:\Rithun\Github\Clg-Assistant
├── README.md
├── requirements.txt
├── room_layout.json
├── faculty_layout.json
├── kiosk
│   ├── campus_state.py
│   ├── gesture_engine.py
│   ├── main.py
│   ├── mqtt_client.py
│   └── ui.py
├── esp32
│   ├── classroom_node.py
│   ├── config.py
│   └── faculty_node.py
└── .venv
```

Notes:

- `.venv` exists inside the workspace and contains installed packages, but it is environment output rather than source.
- `kiosk/__pycache__` also exists and should be treated as generated output.
- There is no `.git` folder in this workspace.
- There are no automated test files in the source tree.

## 3. Source Inventory

| File | Approx. lines | Purpose |
|---|---:|---|
| `README.md` | 144 | Setup, hardware wiring, MQTT topics, testing checklist, operational notes |
| `requirements.txt` | 7 | Python dependency pins/ranges |
| `room_layout.json` | 8 | Sample classroom layout data |
| `faculty_layout.json` | 8 | Sample faculty directory data |
| `kiosk/campus_state.py` | 120 | Thread-safe singleton state store for rooms and faculty |
| `kiosk/gesture_engine.py` | 343 | Webcam capture, MediaPipe Hands processing, gesture classification, annotated preview |
| `kiosk/main.py` | 133 | Application entry point and subsystem orchestration |
| `kiosk/mqtt_client.py` | 166 | Thread-safe MQTT wrapper around Paho MQTT |
| `kiosk/ui.py` | 514 | Pygame kiosk UI, routing, rendering, TTS, queues |
| `esp32/classroom_node.py` | 135 | MicroPython classroom occupancy publisher |
| `esp32/config.py` | 8 | Shared ESP32 Wi-Fi, MQTT, and node ID constants |
| `esp32/faculty_node.py` | 100 | MicroPython faculty request notification panel |

Total non-venv source/doc/config size: about 75,766 bytes.

## 4. Dependencies

From `requirements.txt`:

```text
mediapipe==0.10.14
opencv-python>=4.8.1.78
numpy>=1.24.4,<2.0
paho-mqtt>=1.6.1
pygame>=2.5.2
pyttsx3>=2.90
protobuf>=3.20.3,<5.0.0
```

Runtime tools mentioned in `README.md`:

- Mosquitto MQTT broker.
- `mpremote` for copying MicroPython files to ESP32.
- `esptool` for flashing ESP32 MicroPython firmware.

Hardware prerequisites:

- Windows or another Python-capable kiosk host.
- Python 3.10 or newer.
- Webcam.
- 1080p display.
- MQTT broker reachable by kiosk and ESP32 devices.
- ESP32 boards.
- IR sensors for classroom entry/exit detection.
- LED and buzzer for faculty notification panel.

## 5. High-Level Architecture

```mermaid
flowchart LR
    Camera["Webcam"] --> GestureEngine["kiosk.gesture_engine<br/>MediaPipe + OpenCV"]
    GestureEngine --> UI["kiosk.ui<br/>Pygame Kiosk UI"]
    UI --> ActionQueue["UI action_queue"]
    ActionQueue --> MainActionLoop["kiosk.main action_loop"]
    MainActionLoop --> MQTTClient["kiosk.mqtt_client"]
    MQTTClient --> Broker["MQTT Broker"]
    Broker --> ClassroomNode["ESP32 Classroom Node<br/>occupancy publisher"]
    Broker --> FacultyNode["ESP32 Faculty Node<br/>LED/buzzer panel"]
    MQTTClient --> CampusState["kiosk.campus_state<br/>thread-safe state"]
    CampusState --> UI
```

Main runtime subsystems:

- Gesture thread: captures webcam frames, classifies stable gestures, pushes gestures and frames into the UI.
- State thread: periodically pushes `CampusState.snapshot()` into the UI every 0.5 seconds.
- Action thread: reads UI actions and publishes faculty requests over MQTT.
- Pygame main loop: renders the UI, drains gesture/state queues, handles page changes and timers.
- Paho MQTT network thread: receives room and faculty MQTT messages and calls registered callbacks.

## 6. Kiosk Runtime Flow

Entrypoint:

```bash
python -m kiosk.main --broker 127.0.0.1 --broker-port 1883 --room-layout room_layout.json --faculty-layout faculty_layout.json --accessibility
```

Startup sequence in `kiosk/main.py`:

1. Parse required CLI arguments.
2. Load room and faculty layout JSON files.
3. Initialize the `CampusState` singleton.
4. Configure rooms and faculty in the state store.
5. Create `GestureEngine`, `MQTTClient`, and `KioskUI`.
6. Register signal handlers for `SIGINT` and `SIGTERM`.
7. Connect to MQTT broker.
8. Subscribe to:
   - `campus/classroom/+/occupancy`
   - `campus/faculty/+/status`
   - `campus/faculty/+/ack`
9. Start three daemon threads:
   - `gesture-loop`
   - `state-loop`
   - `action-loop`
10. Run `ui.run(stop_event)` on the main thread.
11. On shutdown, stop MQTT, release webcam/MediaPipe resources, and join threads.

## 7. Data Models

### RoomState

Defined in `kiosk/campus_state.py`.

Fields:

- `occupancy_count: int`
- `capacity: int`
- `available: bool`
- `last_updated: float`
- `name: str`
- `x: int`
- `y: int`
- `width: int`
- `height: int`

Availability rule:

```text
available = occupancy_count < 5
```

The constant is `ROOM_AVAILABLE_THRESHOLD = 5`.

### FacultyState

Fields:

- `name: str`
- `dept: str`
- `room: str`
- `status: Literal["AVAILABLE", "BUSY"]`

Known status constants:

- `AVAILABLE`
- `BUSY`

### GestureResult

Defined in `kiosk/gesture_engine.py`.

Fields:

- `gesture_name: str`
- `confidence: float`
- `timestamp: float`

### MQTT Payload Dataclasses

Defined in `kiosk/mqtt_client.py`.

`OccupancyMessage`:

- `room_id: str`
- `count: int`
- `ts: int`

`FacultyRequestMessage`:

- `faculty_id: str`
- `student_msg: str`
- `ts: int`

## 8. Layout JSON Contracts

### Room Layout

The kiosk accepts either:

- A top-level list of room objects.
- An object with a top-level `rooms` list.

Current `room_layout.json`:

```json
{
  "rooms": [
    { "room_id": "A101", "name": "Room A101", "capacity": 30, "x": 80, "y": 60, "width": 120, "height": 90 },
    { "room_id": "A102", "name": "Room A102", "capacity": 28, "x": 260, "y": 60, "width": 120, "height": 90 }
  ]
}
```

Room fields:

- `room_id`: unique ID used in MQTT and UI state.
- `name`: UI label.
- `capacity`: displayed capacity metadata.
- `x`, `y`, `width`, `height`: placement on an 800x600 map canvas.
- Optional `occupancy_count`.
- Optional `last_updated`.

### Faculty Layout

The kiosk accepts either:

- A top-level list of faculty objects.
- An object with a top-level `faculty` list.

Current `faculty_layout.json`:

```json
{
  "faculty": [
    { "faculty_id": "FAC001", "name": "Dr. Meera Iyer", "dept": "Computer Science", "room": "B204", "status": "AVAILABLE" },
    { "faculty_id": "FAC002", "name": "Prof. Rahul Nair", "dept": "Electronics", "room": "C118", "status": "BUSY" }
  ]
}
```

Faculty fields:

- `faculty_id`: unique ID used in MQTT and UI state.
- `name`: UI display name.
- `dept`: department label.
- `room`: office/room label.
- `status`: `AVAILABLE` or `BUSY`.

## 9. MQTT Contracts

### Topics

| Topic | Direction | Producer | Consumer | Purpose |
|---|---|---|---|---|
| `campus/classroom/{room_id}/occupancy` | ESP32 to kiosk | Classroom node | Kiosk | Room occupancy updates |
| `campus/faculty/{faculty_id}/request` | Kiosk to ESP32 | Kiosk | Faculty node | Meeting request notification |
| `campus/faculty/{faculty_id}/ack` | ESP32 to kiosk | Faculty node | Kiosk | Acknowledges faculty request |
| `campus/faculty/{faculty_id}/status` | External/optional to kiosk | Optional publisher | Kiosk | Faculty availability status |

### Occupancy Payload

```json
{
  "room_id": "A101",
  "count": 3,
  "ts": 1710000000000
}
```

Kiosk behavior:

- Parses `room_id`, `count`, and `ts`.
- Updates `CampusState.update_room(room_id, count)`.
- Ignores payload `ts` for state timestamp and uses local `time.time()` for `last_updated`.

Classroom node behavior:

- Publishes QoS 1.
- Publishes on count changes.
- Republishes at least every 5 seconds.

### Faculty Request Payload

```json
{
  "faculty_id": "FAC001",
  "student_msg": "Meeting request at kiosk for Dr. Meera Iyer",
  "ts": 1710000000000
}
```

Kiosk behavior:

- Sent when user selects a faculty row and performs `PEACE_SIGN`.
- Published to `campus/faculty/{faculty_id}/request`.
- Immediately sets local faculty status to `BUSY`.

Faculty node behavior:

- Subscribes to its own configured `FACULTY_ID`.
- Turns LED on for 5 seconds.
- Turns buzzer on for 1 second.
- Publishes acknowledgement.

### Faculty Ack Payload

Current faculty node publishes:

```json
{
  "faculty_id": "FAC001",
  "student_msg": "...",
  "ts": 1710000000000,
  "status": "AVAILABLE"
}
```

Kiosk behavior:

- For `/ack` topics, forces faculty status to `AVAILABLE`, regardless of payload status.

## 10. Gesture System

Gesture constants:

- `OPEN_PALM`
- `FIST`
- `SWIPE_LEFT`
- `SWIPE_RIGHT`
- `POINT_UP`
- `POINT_DOWN`
- `PEACE_SIGN`
- `NO_GESTURE`

Gesture recognition implementation:

- Uses MediaPipe Hands via `mediapipe.python.solutions.hands`.
- Captures a single hand by default.
- Uses OpenCV `VideoCapture`.
- Mirrors frames horizontally with `cv2.flip(frame, 1)`.
- Converts BGR to RGB for MediaPipe.
- Draws hand landmarks and classifier labels on the webcam frame.
- Maintains a motion history deque of 16 palm-center points for swipe detection.

Static gesture classification:

- `FIST`: no fingers extended.
- `OPEN_PALM`: all fingers extended; confidence increases with finger spread.
- `POINT_UP`: index finger only, roughly vertical, tip above PIP.
- `POINT_DOWN`: index finger only, roughly vertical, tip below PIP.
- `PEACE_SIGN`: index and middle extended; ring and pinky folded.

Swipe classification:

- Requires at least six motion-history frames.
- Requires at least two non-thumb fingers extended.
- Requires horizontal displacement of at least `0.10` normalized units.
- Requires horizontal motion to dominate vertical motion.
- Requires velocity of at least `0.22`.
- Requires broadly monotonic horizontal motion.

Stability filtering:

- Default static gestures require 12 consecutive frames.
- Swipe gestures require `max(6, stability_frames // 2)`.
- A gesture fires once until the gesture changes or no gesture is detected.

Standalone gesture test:

```bash
python -m kiosk.gesture_engine
```

## 11. UI Pages and Routing

Pygame UI constants:

- Default resolution: `1920x1080`.
- Frame rate: `30 FPS`.
- Map canvas: `800x600`.
- Pages:
  - `HOME`
  - `MAP`
  - `CLASSROOMS`
  - `FACULTY`
  - `MEETING_SENT`
  - `ACCESSIBILITY`

### Routing Table

| Current page | Gesture | Result |
|---|---|---|
| `HOME` | `OPEN_PALM` | `MAP` |
| `HOME` | `FIST` | `CLASSROOMS` |
| `HOME` | `SWIPE_LEFT` | `ACCESSIBILITY` |
| `HOME` | `SWIPE_RIGHT` | `MAP` |
| `HOME` | `POINT_DOWN` | `FACULTY` |
| `MAP` | `OPEN_PALM` | `HOME` |
| `MAP` | `SWIPE_LEFT` | `HOME` |
| `MAP` | `SWIPE_RIGHT` | `CLASSROOMS` |
| `MAP` | `FIST` | `CLASSROOMS` |
| `CLASSROOMS` | `OPEN_PALM` | `HOME` |
| `CLASSROOMS` | `SWIPE_LEFT` | `MAP` |
| `CLASSROOMS` | `SWIPE_RIGHT` | `FACULTY` |
| `CLASSROOMS` | `POINT_UP` | Scroll up |
| `CLASSROOMS` | `POINT_DOWN` | Scroll down |
| `FACULTY` | `OPEN_PALM` | `HOME` |
| `FACULTY` | `SWIPE_LEFT` | `CLASSROOMS` |
| `FACULTY` | `SWIPE_RIGHT` | `ACCESSIBILITY` |
| `FACULTY` | `POINT_UP` | Move selected faculty row up |
| `FACULTY` | `POINT_DOWN` | Move selected faculty row down |
| `FACULTY` | `PEACE_SIGN` | Send faculty request |
| `ACCESSIBILITY` | `OPEN_PALM` | `HOME` |
| `ACCESSIBILITY` | `SWIPE_LEFT` | `FACULTY` |
| `ACCESSIBILITY` | `FIST` | Toggle accessibility |
| `MEETING_SENT` | `OPEN_PALM` | `HOME` |

Default fallback:

- If a page has no route for a gesture and the gesture is `OPEN_PALM`, the UI returns to `HOME`.

### UI Screens

Home:

- Displays `CampusAssist` logo text.
- Displays tagline.
- Displays gesture guide cards for seven supported gestures.

Map:

- Draws a simplified campus route/path.
- Draws classroom rectangles based on `room_layout.json`.
- Colors rooms green if available and red if occupied/busy.
- Shows a `You are here` marker.
- Shows availability legend.

Classrooms:

- Displays room cards in a 4-column scrollable grid.
- Shows room name, capacity, last update time, availability, and occupancy badge.

Faculty:

- Displays faculty rows.
- Tracks selected faculty index.
- Uses `POINT_UP` and `POINT_DOWN` to move selection.
- Uses `PEACE_SIGN` to send request.

Meeting Sent:

- Confirmation page with check mark.
- Auto-returns to `HOME` after 3 seconds.

Accessibility:

- Shows current large text + TTS state.
- Uses `FIST` to toggle accessibility.

Webcam thumbnail:

- Bottom-right overlay.
- Uses the latest annotated frame from the gesture engine.
- Thumbnail size is 160x120 inside a 180x140 border.

Text-to-speech:

- Uses `pyttsx3`.
- Runs a daemon worker thread.
- Announces page summaries only when `accessibility_enabled` is true.

Important UI limitation:

- Accessibility mode changes `accessibility_enabled`, but font objects are only sized during `KioskUI.__init__`. Toggling accessibility after startup enables/disables TTS but does not rebuild fonts, so large-text mode does not visually change after runtime toggling.

## 12. Campus State Store

`CampusState` is a singleton implemented with:

- Class-level `_instance`.
- Class-level `_instance_lock`.
- Instance-level `threading.RLock`.

Responsibilities:

- Store rooms in `self.rooms: dict[str, RoomState]`.
- Store faculty in `self.faculty: dict[str, FacultyState]`.
- Configure initial state from layout files.
- Update room occupancy from MQTT.
- Update faculty status from MQTT or UI actions.
- Return serializable snapshots using `dataclasses.asdict`.
- Serialize snapshots to JSON.

Behavior details:

- Unknown room IDs received over MQTT are added dynamically with default capacity 5.
- Unknown faculty IDs are added dynamically with `dept="General"` and `room="Unknown"`.
- Room occupancy is clamped at zero.
- Room availability is based on the hard-coded threshold 5, not the room capacity.

## 13. MQTT Client Wrapper

`MQTTClient` wraps `paho.mqtt.client.Client`.

Features:

- Supports both newer Paho versions with `CallbackAPIVersion` and older versions.
- Connects with `clean_session=True`.
- Uses QoS 1 for publish and subscribe.
- Waits up to 10 seconds for initial connection.
- Restores subscriptions after connection.
- Starts Paho network loop with `loop_start()`.
- Maintains a reconnect thread with exponential backoff up to 30 seconds.
- Decodes inbound MQTT payloads as JSON.
- Drops non-JSON messages.
- Dispatches callbacks using `mqtt.topic_matches_sub`.
- Also enqueues inbound messages into an exposed `asyncio.Queue`.

Important implementation detail:

- `_enqueue_message()` waits on `future.result(timeout=2.0)` from the Paho callback thread. If the asyncio loop stalls, MQTT callbacks can block for up to two seconds.
- The exposed `message_queue` is currently not consumed anywhere in this project.

## 14. ESP32 Classroom Node

File: `esp32/classroom_node.py`

Purpose:

- Connect to Wi-Fi.
- Sync time via NTP.
- Connect to MQTT broker.
- Count entry/exit sensor events.
- Publish occupancy to `campus/classroom/{ROOM_ID}/occupancy`.
- Blink heartbeat LED.
- Reset the board on failures.

Constants:

- `ENTRY_PIN = 14`
- `EXIT_PIN = 27`
- `HEARTBEAT_LED_PIN = 2`
- `DEBOUNCE_MS = 300`
- `PUBLISH_INTERVAL_MS = 5000`
- `WATCHDOG_LIMIT_MS = 60000`
- `HEARTBEAT_PERIOD_MS = 2000`

Hardware assumptions:

- Entry and exit sensors are digital and use `Pin.IN, Pin.PULL_UP`.
- Trigger logic detects a transition from `0` to `1`.
- Heartbeat LED is on GPIO 2.

Runtime behavior:

- Initial occupancy is zero.
- Entry event increments occupancy.
- Exit event decrements occupancy but clamps at zero.
- Publishes immediately on count change.
- Publishes periodically every five seconds.
- Uses QoS 1.
- Feeds a machine watchdog if available.
- Resets if publish acknowledgement health stalls for more than 60 seconds.

Important implementation note:

- `umqtt.simple.MQTTClient.publish(..., qos=1)` is synchronous in common MicroPython implementations. The code treats successful return from publish as acknowledgement health by setting `last_ack_ms = last_publish_ms`.

## 15. ESP32 Faculty Node

File: `esp32/faculty_node.py`

Purpose:

- Connect to Wi-Fi.
- Sync time via NTP.
- Connect to MQTT.
- Subscribe to `campus/faculty/{FACULTY_ID}/request`.
- Activate LED and buzzer when a request arrives.
- Publish acknowledgement to `campus/faculty/{FACULTY_ID}/ack`.

Constants:

- `LED_PIN = 2`
- `BUZZER_PIN = 4`
- `LED_ON_MS = 5000`
- `BUZZER_ON_MS = 1000`

Runtime behavior:

- LED turns on for 5 seconds per request.
- Buzzer turns on for 1 second per request.
- Malformed JSON still triggers a fallback acknowledgement payload.
- Main loop calls `check_msg()` every 50 ms.
- Any exception turns outputs off, waits one second, and resets the board.

## 16. ESP32 Shared Config

File: `esp32/config.py`

```python
WIFI_SSID = "YOUR_WIFI_SSID"
WIFI_PASS = "YOUR_WIFI_PASSWORD"
MQTT_BROKER = "192.168.1.3"
MQTT_PORT = 1883
ROOM_ID = "A101"
FACULTY_ID = "FAC001"
CAPACITY_THRESHOLD = 5
```

Notes:

- `CAPACITY_THRESHOLD` exists but is not currently imported or used by either ESP32 node.
- `ROOM_ID` and `FACULTY_ID` are both in the shared config, so a copied config file must be edited depending on node role.
- The README instructs users to edit this file before flashing.

## 17. Setup and Run Instructions

### Python Kiosk Setup

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

### Run Kiosk

```bash
python -m kiosk.main ^
  --broker 127.0.0.1 ^
  --broker-port 1883 ^
  --room-layout room_layout.json ^
  --faculty-layout faculty_layout.json ^
  --accessibility
```

### Run Gesture Standalone Test

```bash
python -m kiosk.gesture_engine
```

### Mosquitto Broker

Minimal trusted-LAN config:

```conf
listener 1883
allow_anonymous true
```

Start broker:

```bash
mosquitto -v
```

### ESP32 Flashing and Copying

Install tools:

```bash
pip install mpremote esptool
```

Flash firmware:

```bash
esptool.py --chip esp32 --port COM3 erase_flash
esptool.py --chip esp32 --port COM3 --baud 460800 write_flash -z 0x1000 ESP32_GENERIC-20240602-v1.23.0.bin
```

Classroom node:

```bash
mpremote connect COM3 fs cp esp32/config.py :
mpremote connect COM3 fs cp esp32/classroom_node.py :main.py
mpremote connect COM3 reset
```

Faculty node:

```bash
mpremote connect COM4 fs cp esp32/config.py :
mpremote connect COM4 fs cp esp32/faculty_node.py :main.py
mpremote connect COM4 reset
```

## 18. Hardware Wiring

Classroom ESP32:

- Entry IR sensor output to GPIO 14.
- Exit IR sensor output to GPIO 27.
- Heartbeat LED to GPIO 2.
- Sensor grounds to ESP32 GND.
- Sensor VCC to suitable 3.3V or 5V depending on module.

Faculty ESP32:

- LED to GPIO 2.
- Buzzer to GPIO 4.
- Shared ground between ESP32 and buzzer driver circuit.

## 19. Verification Performed While Preparing This Report

Commands attempted:

```powershell
Get-ChildItem -Force
Get-ChildItem -Recurse -File -Exclude *.pyc | Where-Object { $_.FullName -notlike '*\.venv\*' }
Select-String -Path kiosk\*.py,esp32\*.py -Pattern '^class |^def |^    def '
git status --short
```

Findings:

- Source files were readable.
- The workspace is not a Git repository.
- `rg --files` could not run because `rg.exe` returned `Access is denied`, so PowerShell listing was used instead.
- A Python syntax compile check was attempted with `.venv\Scripts\python.exe -m py_compile ...`, but the venv Python launcher failed because it references a missing base interpreter path:

```text
Unable to create process using '"C:\Users\Rithun\AppData\Local\Programs\Python\Python311\python.exe" ...'
```

- The Windows `py` launcher is not available in this shell.
- No full runtime test was performed because the kiosk requires a working Python interpreter, webcam, Pygame display, MediaPipe, and MQTT broker.

## 20. Current Known Gaps and Risks

### Environment and Packaging

- The checked workspace includes `.venv`, but the virtual environment appears broken because its Python executable points to a missing base interpreter.
- There is no `pyproject.toml`, `setup.py`, `Makefile`, or script wrapper.
- There is no `.gitignore`; generated files like `.venv` and `__pycache__` are present in the workspace.
- There is no lockfile.

### Testing

- No automated unit, integration, or hardware simulation tests exist.
- Gesture recognition logic has no synthetic landmark tests.
- MQTT wrapper has no mocked broker/client tests.
- UI routing has no tests.
- ESP32 nodes have no simulation tests for sensor transitions or MQTT behavior.

### Robustness

- `kiosk/main.py` assumes valid MQTT payloads contain required keys. Missing `room_id`, `count`, or `ts` could raise exceptions in callbacks.
- The UI action loop marks faculty as `BUSY` immediately, but the faculty ack sets the status back to `AVAILABLE` as soon as the request is received, even though the LED remains on for 5 seconds.
- The room availability threshold is hard-coded as 5, independent of each room's `capacity`.
- `esp32/config.py` has a `CAPACITY_THRESHOLD` constant that is unused.
- Classroom and faculty Wi-Fi connection loops can block forever if credentials are wrong or Wi-Fi is unavailable.
- ESP32 nodes reset on any loop exception, which is simple but may hide recoverable transient errors.
- Faculty node has no explicit MQTT reconnect loop; it resets on errors.
- Classroom node's MQTT health model depends on synchronous publish success rather than a distinct acknowledgement callback.

### UI and Accessibility

- Runtime toggling of accessibility does not rebuild font sizes, so "Large Text" only fully applies if enabled at startup.
- The UI uses fixed 1920x1080 dimensions by default; there is no responsive scaling for smaller screens.
- Text may overflow if many rooms/faculty are added or if names/departments are long.
- The home page uses large cards and a fixed 3-column guide layout.
- Faculty page does not scroll, so many faculty entries can run off screen.
- Classroom page scrolls vertically but has no visible scrollbar or bounds indicator.

### Security

- README suggests `allow_anonymous true` for trusted LAN testing.
- MQTT traffic is unauthenticated and unencrypted.
- Wi-Fi credentials are stored directly in `esp32/config.py`.
- No input authentication exists for MQTT status or request topics; any network client can publish fake occupancy/status/request messages if broker access is open.

### Operations

- No logging or persistent telemetry on ESP32 nodes beyond hardware LED behavior.
- No persisted room/faculty state across kiosk restarts.
- No admin UI to edit layout JSON or node IDs.
- No broker discovery or health screen in kiosk UI.

## 21. Suggested Improvements for Further Analysis

High priority:

- Repair/recreate Python virtual environment and verify the application can start.
- Add `.gitignore` for `.venv`, `__pycache__`, logs, and local config.
- Add unit tests for:
  - `CampusState`.
  - `load_layout`.
  - UI routing table behavior.
  - Gesture classifier using synthetic landmarks.
  - MQTT payload validation.
- Harden MQTT callbacks against malformed payloads.
- Decide whether room availability should use fixed threshold 5, room capacity, or a configurable per-room threshold.
- Split ESP32 config by node role or document a safer flashing workflow.

Medium priority:

- Make accessibility font changes apply when toggled at runtime.
- Add faculty list scrolling.
- Add MQTT connection status to the UI.
- Add broker authentication/TLS options.
- Add a simulator script for classroom and faculty MQTT messages.
- Use a persistent local state file if last known occupancy/status matters across restarts.

Low priority:

- Add prettier gesture icons or image assets.
- Add UI scaling for non-1080p displays.
- Add a package entry point such as `campus-kiosk`.
- Add project metadata and pinned reproducible dependency lock.

## 22. Good Claude Follow-Up Prompts

Use any of these prompts with Claude after sharing this report:

```text
Review this project report and identify the top 10 correctness, reliability, and deployment risks. Prioritize issues that could break a live demo.
```

```text
Using the project report, design a focused test plan for the Python kiosk and MicroPython ESP32 nodes. Include unit tests, mocked MQTT tests, and manual hardware tests.
```

```text
Based on this report, propose a minimal set of code changes to make the project demo-ready in one day. Separate must-fix from nice-to-have.
```

```text
Analyze the gesture recognition approach described here. What failure modes should we expect in a real classroom/lobby lighting environment, and how can we mitigate them without training a new model?
```

```text
Suggest a secure MQTT deployment model for this campus kiosk prototype while keeping setup simple for a college project demo.
```

## 23. Important Files Claude Should Inspect Directly

For deeper code-level analysis, inspect these files in order:

1. `kiosk/main.py`
2. `kiosk/ui.py`
3. `kiosk/gesture_engine.py`
4. `kiosk/mqtt_client.py`
5. `kiosk/campus_state.py`
6. `esp32/classroom_node.py`
7. `esp32/faculty_node.py`
8. `esp32/config.py`
9. `README.md`
10. `requirements.txt`

## 24. Concise System Summary

The project is a prototype smart campus kiosk. A Python kiosk recognizes hand gestures from webcam video and lets a visitor navigate between home, campus map, classroom availability, faculty directory, and accessibility pages. Live occupancy and faculty status arrive through MQTT. Classroom ESP32 nodes publish occupancy counts from IR sensors. Faculty ESP32 nodes receive meeting requests over MQTT and alert the faculty member using an LED and buzzer. The code is understandable and well-separated by concern, but it currently lacks automated tests, robust packaging, secure MQTT configuration, responsive UI behavior, and verified runtime setup.
