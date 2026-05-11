# Hardware Setup and Demo Runbook

This project is now set up for a presentation demo with one laptop kiosk and two ESP32 boards.

## Demo Architecture

- Laptop: runs Mosquitto MQTT broker, Python kiosk UI, webcam gesture tracking, simulator fallback, and phone QR route server.
- ESP32 1: classroom checker. It counts people at one door using outer and inner IR sensor order and publishes room occupancy.
- ESP32 2: faculty panel. It listens for faculty meeting requests and turns on an LED and buzzer.
- Phone: joins the same Wi-Fi or laptop hotspot, scans the kiosk QR, and opens the selected room route page.

## Laptop Setup

1. Create or repair the Python environment. Use Python 3.10 or 3.11 for the gesture demo; MediaPipe does not currently provide the required `0.10.14` wheel for Python 3.12.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
```

If the `py` launcher is unavailable, install Python 3.11 from python.org and run the same commands with that interpreter. If `.venv\Scripts\python.exe` reports an old or missing Python install path, delete and recreate `.venv`; Windows virtual environments keep a pointer to the Python installation they were created with.

2. Start Mosquitto on the laptop.

```powershell
mosquitto -v
```

For a trusted demo LAN, Mosquitto can use:

```conf
listener 1883
allow_anonymous true
```

3. Run the kiosk. Use simulator mode for a safe presentation fallback.

```powershell
python -m kiosk.main --broker 127.0.0.1 --broker-port 1883 --simulator --route-port 8080
```

Useful flags:

- `--fullscreen`: opens the kiosk fullscreen.
- `--window-width 1280 --window-height 720`: forces a specific window size. By default the kiosk now fits itself to the current display.
- `--no-gesture`: disables webcam tracking and uses mouse/keyboard backup only.
- `--simulator`: generates room/faculty updates when ESP32 hardware is not ready.

Gesture controls:

- Move index finger: moves the kiosk cursor.
- Pinch thumb and index finger, then release: selects the button, room, or faculty row under the cursor.
- Hold open palm: returns to Home.
- Hold fist: opens Status.
- Mouse wheel, on-screen buttons, and keyboard remain the backup for scrolling and page changes.

## Network Setup

All devices must be on the same network:

- Laptop
- Phone
- Classroom ESP32
- Faculty ESP32

The easiest demo setup is a laptop or phone hotspot. Set `MQTT_BROKER` in `esp32/config.py` to the laptop IP address shown on the kiosk Status page.

The QR phone page is served by the laptop at:

```text
http://<laptop-ip>:8080/route?room=<room_id>
```

The faculty phone notification page is served by the laptop at:

```text
http://<laptop-ip>:8080/faculty?faculty=FAC001
```

Keep this page open on the faculty phone during the demo. When the kiosk sends a meeting request, the page shows the request, attempts a short vibration/sound alert, and lets the faculty tap Available or Busy.

If the QR page does not open on the phone, check that the phone and laptop are on the same Wi-Fi/hotspot and that Windows Firewall allows Python on the private network.

## ESP32 Shared Config

Edit `esp32/config.py` before copying to both boards:

```python
WIFI_SSID = "YOUR_WIFI_SSID"
WIFI_PASS = "YOUR_WIFI_PASSWORD"
MQTT_BROKER = "192.168.1.3"  # laptop IP
MQTT_PORT = 1883
ROOM_ID = "N01"              # classroom ESP live room on map
FACULTY_ID = "FAC001"        # faculty ESP live faculty panel
```

The kiosk map includes all rooms, but the single classroom ESP updates only the configured `ROOM_ID`.

## Classroom Checker ESP32 Wiring

Use `esp32/classroom_node.py`.

| Component | ESP32 Pin |
|---|---|
| Outer/hallway-side IR sensor digital output | GPIO 14 |
| Inner/classroom-side IR sensor digital output | GPIO 27 |
| Heartbeat LED | GPIO 2 |
| Sensor GND | ESP32 GND |
| Sensor VCC | 3.3V or 5V as required by sensor module |

Behavior:

- Outer then inner increments occupancy.
- Inner then outer decrements occupancy but never below zero.
- If only one sensor triggers, the partial sequence is ignored after about 1.5 seconds.
- Occupancy publishes to `campus/classroom/N01/occupancy` by default.
- LED blinks every 2 seconds while running.

## Faculty ESP32 Wiring

Use `esp32/faculty_node.py`.

| Component | ESP32 Pin |
|---|---|
| Notification LED | GPIO 2 |
| Buzzer input | GPIO 4 |
| Shared ground | ESP32 GND |

Behavior:

- Kiosk sends request to `campus/faculty/FAC001/request`.
- Faculty ESP turns buzzer on for 1 second.
- Faculty ESP keeps LED on for 5 seconds.
- Faculty ESP publishes acknowledgement to `campus/faculty/FAC001/ack`.

Use a transistor/driver module for buzzers that need more current than an ESP32 GPIO can safely provide.

## Flashing MicroPython

Install tools on the laptop:

```powershell
pip install mpremote esptool
```

Flash firmware, replacing `COM3` with the correct port:

```powershell
esptool.py --chip esp32 --port COM3 erase_flash
esptool.py --chip esp32 --port COM3 --baud 460800 write_flash -z 0x1000 ESP32_GENERIC-20240602-v1.23.0.bin
```

## Copy Files to ESP32 Boards

Classroom board:

```powershell
mpremote connect COM3 fs cp esp32/config.py :
mpremote connect COM3 fs cp esp32/classroom_node.py :main.py
mpremote connect COM3 reset
```

Faculty board:

```powershell
mpremote connect COM4 fs cp esp32/config.py :
mpremote connect COM4 fs cp esp32/faculty_node.py :main.py
mpremote connect COM4 reset
```

## Demo Checklist

Before presentation:

1. Start Mosquitto.
2. Start kiosk with `--simulator`.
3. Confirm Status page shows route server URL.
4. Select a room on Map using mouse or gesture cursor.
5. Open QR page and scan with phone.
6. Confirm phone opens selected route.
7. Connect classroom ESP and trigger outer then inner to count entry, then inner then outer to count exit.
8. Confirm the matching room count changes on kiosk.
9. Connect faculty ESP and send request from Faculty page.
10. Confirm buzzer and LED activate.

## Troubleshooting

- Camera not working: run with `--no-gesture` and use mouse/keyboard backup.
- MQTT offline: keep `--simulator` enabled for the presentation, then fix broker/IP after demo.
- ESP32 not connecting: verify Wi-Fi credentials, laptop IP, and that the laptop firewall allows port 1883.
- Phone QR not opening: verify same Wi-Fi/hotspot and allow Python through Windows Firewall for port 8080.
- Occupancy not updating: confirm `ROOM_ID` in `esp32/config.py` matches a room on the kiosk map, for example `N01`.
