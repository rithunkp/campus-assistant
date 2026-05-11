# Smart Campus Gesture-Controlled Assistance Kiosk

## Project Overview

The Smart Campus Assistance Kiosk is a Python-based interactive system designed to help visitors and students navigate a campus without touching the screen. The kiosk uses webcam hand gestures for control, displays classroom availability, shows routes to selected rooms, and can notify faculty members through ESP32-based hardware nodes.

The project also includes a simulator mode so the full kiosk demo can be tested without ESP32 boards connected.

## Objectives

- Provide a touch-free kiosk interface using camera-based hand gestures.
- Show a two-floor campus map with classroom locations and occupancy status.
- Generate route guidance from the kiosk position to a selected room.
- Hand off the selected route to a phone through a QR code and local web server.
- Integrate ESP32 classroom nodes for occupancy updates.
- Integrate ESP32 faculty nodes for meeting request alerts using LED and buzzer.
- Keep the system demo-ready even when hardware is unavailable.

## Main Components

### Kiosk Application

The kiosk is built with Pygame and runs as a desktop application. It contains pages for Home, Map, Rooms, Faculty, Status, and QR handoff. The UI now scales to the current display so it works on laptop screens as well as larger monitors.

### Gesture Engine

The gesture engine uses OpenCV and MediaPipe Hands. It tracks the index fingertip as a cursor and detects pinch gestures for selection. The demo focuses on reliable cursor movement and pinch selection, with only two held backup gestures: open palm for Home and fist for Status.

### Route Server

The route server is a small local HTTP server. When a room is selected, the kiosk generates a QR code pointing to a phone-friendly route page. The phone page shows the selected room, occupancy details, floor/wing information, and a mini map with the highlighted path.

### Campus State

The campus state module stores classroom occupancy and faculty availability. It is shared by the kiosk UI, simulator, MQTT callbacks, and phone route server.

### MQTT Integration

MQTT is used for communication between the kiosk and ESP32 nodes. Classroom nodes publish occupancy updates, while faculty nodes receive meeting requests and send acknowledgements.

### ESP32 Hardware Nodes

The classroom ESP32 uses entry and exit IR sensors to update occupancy. The faculty ESP32 listens for meeting requests and activates an LED and buzzer.

## Demo Mode

The project can run without hardware using:

```powershell
python -m kiosk.main --simulator --no-gesture
```

For camera gesture testing:

```powershell
python -m kiosk.main --simulator
```

Simulator mode generates changing room occupancy and faculty availability so the kiosk appears live during a presentation.

## Current Gesture Controls

- Move index finger: cursor movement.
- Pinch thumb and index finger, then release: select.
- Hold open palm: go to Home.
- Hold fist: open Status.
- Mouse and keyboard remain available for scrolling, page changes, and backup controls.

## Hardware Expansion

The system is ready for ESP32 integration through MQTT topics:

- `campus/classroom/{room_id}/occupancy`
- `campus/faculty/{faculty_id}/request`
- `campus/faculty/{faculty_id}/ack`
- `campus/faculty/{faculty_id}/status`

The kiosk can run with simulator fallback until the ESP32 boards are flashed and connected to the same Wi-Fi network.

## Conclusion

This project demonstrates a practical smart-campus kiosk with gesture interaction, live campus state, phone route handoff, and IoT hardware integration. The current version is suitable for demonstration without hardware and can be extended by connecting ESP32 classroom and faculty nodes.
