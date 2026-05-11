"""MicroPython classroom occupancy node for an ESP32.

The node counts single-door entry and exit events from two IR sensors,
publishes occupancy updates to MQTT, and uses a software watchdog policy to
reboot if MQTT QoS acknowledgements stop arriving for too long.
"""

import machine
import network
import time
import ubinascii
import ujson
import ntptime

from machine import Pin
from umqtt.simple import MQTTClient

from config import CAPACITY_THRESHOLD, MQTT_BROKER, MQTT_PORT, ROOM_ID, WIFI_PASS, WIFI_SSID


OUTER_SENSOR_PIN = 14
INNER_SENSOR_PIN = 27
HEARTBEAT_LED_PIN = 2
DEBOUNCE_MS = 300
SEQUENCE_TIMEOUT_MS = 1500
PUBLISH_INTERVAL_MS = 5000
WATCHDOG_LIMIT_MS = 60000
HEARTBEAT_PERIOD_MS = 2000
SENSOR_ACTIVE_STATE = 0
OUTER_SENSOR = "outer"
INNER_SENSOR = "inner"


class ClassroomNode:
    """Monitor door sensor order and publish occupancy to the campus broker."""

    def __init__(self) -> None:
        """Initialise pins, counters, Wi-Fi, and MQTT client state."""
        self.outer_sensor = Pin(OUTER_SENSOR_PIN, Pin.IN, Pin.PULL_UP)
        self.inner_sensor = Pin(INNER_SENSOR_PIN, Pin.IN, Pin.PULL_UP)
        self.heartbeat_led = Pin(HEARTBEAT_LED_PIN, Pin.OUT)
        self.occupancy_count = 0
        self.last_outer_trigger_ms = 0
        self.last_inner_trigger_ms = 0
        self.pending_sensor = None
        self.pending_sensor_ms = 0
        self.last_publish_ms = 0
        self.last_ack_ms = time.ticks_ms()
        self.last_heartbeat_ms = 0
        self.outer_last_state = self.outer_sensor.value()
        self.inner_last_state = self.inner_sensor.value()
        self.client = None
        try:
            self.wdt = machine.WDT(timeout=8000)
        except Exception:
            self.wdt = None

    def sync_time(self) -> None:
        """Synchronise the RTC using NTP so payload timestamps use epoch milliseconds."""
        try:
            ntptime.settime()
        except Exception:
            pass

    def connect_wifi(self) -> network.WLAN:
        """Connect to the configured Wi-Fi network."""
        wlan = network.WLAN(network.STA_IF)
        wlan.active(True)
        if wlan.isconnected():
            return wlan

        wlan.connect(WIFI_SSID, WIFI_PASS)
        while not wlan.isconnected():
            time.sleep_ms(250)
        return wlan

    def connect_mqtt(self) -> None:
        """Connect to the MQTT broker and prepare the topic namespace."""
        client_id = b"classroom-" + ubinascii.hexlify(machine.unique_id())
        self.client = MQTTClient(client_id=client_id, server=MQTT_BROKER, port=MQTT_PORT, keepalive=30)
        self.client.connect()
        self.last_ack_ms = time.ticks_ms()

    def epoch_ms(self) -> int:
        """Return the best available epoch-millisecond timestamp."""
        try:
            return int(time.time() * 1000)
        except Exception:
            return int(time.ticks_ms())

    def publish_occupancy(self) -> None:
        """Publish the current occupancy count using QoS 1."""
        payload = ujson.dumps(
            {
                "room_id": ROOM_ID,
                "count": self.occupancy_count,
                "ts": self.epoch_ms(),
            }
        )
        topic = "campus/classroom/{}/occupancy".format(ROOM_ID)
        self.client.publish(topic, payload, qos=1)
        self.last_publish_ms = time.ticks_ms()
        self.last_ack_ms = self.last_publish_ms

    def update_from_sensors(self) -> None:
        """Detect outer-inner or inner-outer activation sequences."""
        now = time.ticks_ms()

        if self.pending_sensor is not None and time.ticks_diff(now, self.pending_sensor_ms) > SEQUENCE_TIMEOUT_MS:
            self.pending_sensor = None

        outer_state = self.outer_sensor.value()
        if outer_state == SENSOR_ACTIVE_STATE and self.outer_last_state != SENSOR_ACTIVE_STATE and time.ticks_diff(now, self.last_outer_trigger_ms) > DEBOUNCE_MS:
            self.last_outer_trigger_ms = now
            self.record_sensor_edge(OUTER_SENSOR, now)
        self.outer_last_state = outer_state

        inner_state = self.inner_sensor.value()
        if inner_state == SENSOR_ACTIVE_STATE and self.inner_last_state != SENSOR_ACTIVE_STATE and time.ticks_diff(now, self.last_inner_trigger_ms) > DEBOUNCE_MS:
            self.last_inner_trigger_ms = now
            self.record_sensor_edge(INNER_SENSOR, now)
        self.inner_last_state = inner_state

    def record_sensor_edge(self, sensor_name: str, now: int) -> None:
        """Count direction only after the opposite sensor confirms the sequence."""
        if self.pending_sensor is None:
            self.pending_sensor = sensor_name
            self.pending_sensor_ms = now
            return

        if self.pending_sensor == sensor_name:
            self.pending_sensor_ms = now
            return

        if time.ticks_diff(now, self.pending_sensor_ms) > SEQUENCE_TIMEOUT_MS:
            self.pending_sensor = sensor_name
            self.pending_sensor_ms = now
            return

        if self.pending_sensor == OUTER_SENSOR and sensor_name == INNER_SENSOR:
            self.occupancy_count += 1
            self.publish_occupancy()
        elif self.pending_sensor == INNER_SENSOR and sensor_name == OUTER_SENSOR:
            self.occupancy_count = max(0, self.occupancy_count - 1)
            self.publish_occupancy()

        self.pending_sensor = None

    def update_status_light(self) -> None:
        """Keep D2/GPIO2 on when the room is full, otherwise blink as heartbeat."""
        if self.occupancy_count >= CAPACITY_THRESHOLD:
            self.heartbeat_led.on()
            return

        now = time.ticks_ms()
        if time.ticks_diff(now, self.last_heartbeat_ms) >= HEARTBEAT_PERIOD_MS:
            self.heartbeat_led.on()
            time.sleep_ms(80)
            self.heartbeat_led.off()
            self.last_heartbeat_ms = now

    def watchdog_check(self) -> None:
        """Reset the board if MQTT acknowledgements have stalled for too long."""
        if self.wdt is not None:
            self.wdt.feed()
        now = time.ticks_ms()
        if time.ticks_diff(now, self.last_ack_ms) > WATCHDOG_LIMIT_MS:
            machine.reset()

    def ensure_periodic_publish(self) -> None:
        """Republish occupancy at least every 5 seconds."""
        now = time.ticks_ms()
        if time.ticks_diff(now, self.last_publish_ms) >= PUBLISH_INTERVAL_MS:
            self.publish_occupancy()

    def run(self) -> None:
        """Run the classroom sensor loop forever with automatic reconnects."""
        self.connect_wifi()
        self.sync_time()
        self.connect_mqtt()
        self.publish_occupancy()

        while True:
            try:
                self.update_from_sensors()
                self.ensure_periodic_publish()
                self.update_status_light()
                self.watchdog_check()
                time.sleep_ms(50)
            except Exception:
                time.sleep_ms(1000)
                machine.reset()


node = ClassroomNode()
node.run()
