"""MicroPython faculty notification panel for an ESP32."""

import machine
import network
import time
import ubinascii
import ujson
import ntptime

from machine import Pin
from umqtt.simple import MQTTClient

from config import FACULTY_ID, MQTT_BROKER, MQTT_PORT, WIFI_PASS, WIFI_SSID


LED_PIN = 2
BUZZER_PIN = 4
LED_ON_MS = 5000
BUZZER_ON_MS = 1000
WIFI_CONNECT_TIMEOUT_MS = 15000
WIFI_RETRY_DELAY_MS = 1000
MQTT_RETRY_DELAY_MS = 2000


class FacultyNode:
    """Listen for faculty requests and trigger the local panel outputs."""

    def __init__(self) -> None:
        """Initialise GPIO and runtime state."""
        self.led = Pin(LED_PIN, Pin.OUT)
        self.buzzer = Pin(BUZZER_PIN, Pin.OUT)
        self.led_deadline_ms = 0
        self.buzzer_deadline_ms = 0
        self.client = None

    def connect_wifi(self) -> network.WLAN:
        """Connect to the configured Wi-Fi network."""
        wlan = network.WLAN(network.STA_IF)
        while True:
            try:
                if not wlan.active():
                    wlan.active(True)
                    time.sleep_ms(250)
                if wlan.isconnected():
                    return wlan

                wlan.disconnect()
                time.sleep_ms(250)
                wlan.connect(WIFI_SSID, WIFI_PASS)
                start_ms = time.ticks_ms()
                while not wlan.isconnected():
                    if time.ticks_diff(time.ticks_ms(), start_ms) > WIFI_CONNECT_TIMEOUT_MS:
                        raise OSError("Wi-Fi connection timed out")
                    time.sleep_ms(250)
                return wlan
            except Exception:
                try:
                    wlan.active(False)
                    time.sleep_ms(500)
                    wlan.active(True)
                except Exception:
                    pass
                self.led.on()
                time.sleep_ms(120)
                self.led.off()
                time.sleep_ms(WIFI_RETRY_DELAY_MS)

    def sync_time(self) -> None:
        """Synchronise the RTC so acknowledgements include epoch timestamps."""
        try:
            ntptime.settime()
        except Exception:
            pass

    def epoch_ms(self) -> int:
        """Return the best available epoch-millisecond timestamp."""
        try:
            return int(time.time() * 1000)
        except Exception:
            return int(time.ticks_ms())

    def connect_mqtt(self) -> None:
        """Connect to MQTT and subscribe to the faculty request topic."""
        while True:
            try:
                client_id = b"faculty-" + ubinascii.hexlify(machine.unique_id())
                self.client = MQTTClient(client_id=client_id, server=MQTT_BROKER, port=MQTT_PORT, keepalive=30)
                self.client.set_callback(self.on_message)
                self.client.connect()
                self.client.subscribe("campus/faculty/{}/request".format(FACULTY_ID), qos=1)
                return
            except Exception:
                self.client = None
                self.led.on()
                time.sleep_ms(80)
                self.led.off()
                time.sleep_ms(80)
                self.led.on()
                time.sleep_ms(80)
                self.led.off()
                time.sleep_ms(MQTT_RETRY_DELAY_MS)

    def on_message(self, topic: bytes, msg: bytes) -> None:
        """Activate outputs and publish an acknowledgement for the request."""
        try:
            payload = ujson.loads(msg.decode("utf-8"))
        except Exception:
            payload = {
                "faculty_id": FACULTY_ID,
                "student_msg": "Invalid payload received",
                "ts": self.epoch_ms(),
            }

        now = time.ticks_ms()
        self.led_deadline_ms = time.ticks_add(now, LED_ON_MS)
        self.buzzer_deadline_ms = time.ticks_add(now, BUZZER_ON_MS)
        self.led.on()
        self.buzzer.on()

        ack_payload = ujson.dumps(
            {
                "faculty_id": str(payload.get("faculty_id", FACULTY_ID)),
                "student_msg": str(payload.get("student_msg", "")),
                "ts": int(payload.get("ts", self.epoch_ms())),
                "status": "AVAILABLE",
            }
        )
        self.client.publish("campus/faculty/{}/ack".format(FACULTY_ID), ack_payload, qos=1)

    def update_outputs(self) -> None:
        """Turn off outputs once their active intervals expire."""
        now = time.ticks_ms()
        if self.buzzer.value() and time.ticks_diff(now, self.buzzer_deadline_ms) >= 0:
            self.buzzer.off()
        if self.led.value() and time.ticks_diff(now, self.led_deadline_ms) >= 0:
            self.led.off()

    def run(self) -> None:
        """Run the faculty panel forever and reconnect after failures."""
        self.connect_wifi()
        self.sync_time()
        self.connect_mqtt()
        while True:
            try:
                self.client.check_msg()
                self.update_outputs()
                time.sleep_ms(50)
            except Exception:
                self.led.off()
                self.buzzer.off()
                time.sleep_ms(1000)
                machine.reset()


node = FacultyNode()
node.run()
