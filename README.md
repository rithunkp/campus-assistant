# Gesture-Controlled Smart Campus Assistance System

This project provides a gesture-driven campus kiosk written in Python 3.10+ and two ESP32 MicroPython node roles:

- `kiosk/`: webcam gesture recognition, MQTT integration, campus state store, and 1080p pygame kiosk UI
- `esp32/classroom_node.py`: classroom occupancy publisher using outer and inner single-door IR sensors
- `esp32/faculty_node.py`: faculty request notification panel with LED and buzzer

## 1. Kiosk Setup

### Prerequisites

- Python 3.10 or newer
- A webcam
- A 1080p display
- An MQTT broker reachable by the kiosk and ESP32 devices

### Install Python dependencies

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

### Run the kiosk

```bash
python -m kiosk.main ^
  --broker 127.0.0.1 ^
  --broker-port 1883 ^
  --room-layout room_layout.json ^
  --faculty-layout faculty_layout.json ^
  --accessibility
```

### Standalone gesture test

```bash
python -m kiosk.gesture_engine
```

## 2. MQTT Broker Setup with Mosquitto

### Windows install

1. Install Mosquitto from the official binaries.
2. Start the broker:

```bash
mosquitto -v
```

### Default listener

Mosquitto listens on TCP port `1883` by default. A minimal `mosquitto.conf` for a trusted LAN test environment is:

```conf
listener 1883
allow_anonymous true
```

Restart Mosquitto after editing the configuration file.

## 3. Room Layout JSON Schema

The kiosk accepts either a top-level JSON list or an object with a `rooms` array.

### Example `room_layout.json`

```json
{
  "rooms": [
    {
      "room_id": "A101",
      "name": "Room A101",
      "capacity": 30,
      "x": 80,
      "y": 60,
      "width": 120,
      "height": 90
    },
    {
      "room_id": "A102",
      "name": "Room A102",
      "capacity": 28,
      "x": 260,
      "y": 60,
      "width": 120,
      "height": 90
    }
  ]
}
```

Field meanings:

- `room_id`: unique classroom identifier
- `name`: label shown in the UI
- `capacity`: informational room capacity
- `x`, `y`, `width`, `height`: map placement in the `800x600` campus map canvas

## 4. Faculty Layout JSON Schema

The kiosk accepts either a top-level JSON list or an object with a `faculty` array.

### Example `faculty_layout.json`

```json
{
  "faculty": [
    {
      "faculty_id": "FAC001",
      "name": "Dr. Meera Iyer",
      "dept": "Computer Science",
      "room": "B204",
      "status": "AVAILABLE"
    },
    {
      "faculty_id": "FAC002",
      "name": "Prof. Rahul Nair",
      "dept": "Electronics",
      "room": "C118",
      "status": "BUSY"
    }
  ]
}
```

## 5. Flashing ESP32 Nodes with MicroPython

### Install tools

```bash
pip install mpremote esptool
```

### Flash MicroPython firmware

```bash
esptool.py --chip esp32 --port COM3 erase_flash
esptool.py --chip esp32 --port COM3 --baud 460800 write_flash -z 0x1000 ESP32_GENERIC-20240602-v1.23.0.bin
```

### Copy node files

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

Before copying files, edit `esp32/config.py` with your Wi-Fi credentials, MQTT broker IP, `ROOM_ID`, and `FACULTY_ID`.

## 6. Hardware Wiring

### Classroom ESP32

- Outer/hallway-side IR sensor output -> GPIO `14`
- Inner/classroom-side IR sensor output -> GPIO `27`
- Heartbeat LED -> GPIO `2`
- Sensor grounds -> ESP32 GND
- Sensor VCC -> suitable `3.3V` or `5V` as required by the module

### Faculty ESP32

- LED -> GPIO `2`
- Buzzer -> GPIO `4`
- Shared ground between ESP32 and buzzer driver circuit

## 7. MQTT Topics

- Classroom occupancy publish: `campus/classroom/{room_id}/occupancy`
- Faculty request publish: `campus/faculty/{faculty_id}/request`
- Faculty request acknowledgement: `campus/faculty/{faculty_id}/ack`
- Optional faculty status updates: `campus/faculty/{faculty_id}/status`

### Occupancy payload

```json
{"room_id": "A101", "count": 3, "ts": 1710000000000}
```

### Faculty request payload

```json
{"faculty_id": "FAC001", "student_msg": "Meeting request at kiosk", "ts": 1710000000000}
```

## 8. Testing Checklist

### Kiosk

1. Run `python -m kiosk.gesture_engine` and verify fingertip tracking, pinch select, open palm, and fist detection.
2. Launch the full kiosk and confirm the webcam thumbnail appears in the lower-right corner.
3. Verify pinch selects UI elements, `OPEN_PALM` returns Home, and `FIST` opens Status.
4. Confirm accessibility mode speaks the active page summary.

### Classroom node

1. Power the ESP32 and verify the LED on GPIO `2` blinks every 2 seconds.
2. Trigger the outer sensor then the inner sensor and confirm occupancy increments.
3. Trigger the inner sensor then the outer sensor and confirm occupancy decrements but never below zero.
4. Verify an MQTT message is sent immediately on a count change and at least every 5 seconds while running.

### Faculty node

1. Publish a request message to `campus/faculty/{FACULTY_ID}/request`.
2. Confirm the buzzer activates for 1 second and the LED stays on for 5 seconds.
3. Verify the node publishes an acknowledgement to `campus/faculty/{FACULTY_ID}/ack`.

## 9. Operational Notes

- The kiosk marks a room as available when `occupancy_count < 5`.
- Classroom MQTT publishes use QoS 1 so the node can treat broker acknowledgements as health signals.
- If the classroom node stops receiving publish acknowledgements for 60 seconds, it reboots automatically.
