"""Thread-safe MQTT wrapper for kiosk-side messaging."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time

from dataclasses import asdict, dataclass, is_dataclass
from typing import Any, Callable, Optional

import paho.mqtt.client as mqtt


LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class OccupancyMessage:
    """Structured occupancy update published by classroom nodes."""

    room_id: str
    count: int
    ts: int


@dataclass(slots=True)
class FacultyRequestMessage:
    """Structured faculty request initiated by the kiosk."""

    faculty_id: str
    student_msg: str
    ts: int


class MQTTClient:
    """Thin wrapper around paho-mqtt with reconnect handling and async queueing."""

    def __init__(self, client_id: str = "smart-campus-kiosk") -> None:
        """Create the underlying MQTT client and background asyncio queue loop."""
        self.client_id = client_id
        if hasattr(mqtt, "CallbackAPIVersion"):
            self._client = mqtt.Client(
                callback_api_version=mqtt.CallbackAPIVersion.VERSION1,
                client_id=client_id,
                clean_session=True,
            )
        else:
            self._client = mqtt.Client(client_id=client_id, clean_session=True)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message
        self._client.on_publish = self._on_publish
        self._subscriptions: dict[str, Callable[[str, dict[str, Any]], None]] = {}
        self._connected = threading.Event()
        self._stop_event = threading.Event()
        self._reconnect_lock = threading.Lock()
        self._reconnect_thread: Optional[threading.Thread] = None
        self._broker_host = "127.0.0.1"
        self._broker_port = 1883
        self._async_loop: Optional[asyncio.AbstractEventLoop] = None
        self._queue_ready = threading.Event()
        self._message_queue: Optional[asyncio.Queue[dict[str, Any]]] = None
        self._loop_thread = threading.Thread(target=self._run_async_loop, daemon=True)
        self._loop_thread.start()
        self._queue_ready.wait(timeout=5.0)

    @property
    def message_queue(self) -> asyncio.Queue[dict[str, Any]]:
        """Expose the internal asyncio queue used for inbound messages."""
        self._queue_ready.wait(timeout=5.0)
        if self._message_queue is None:
            raise RuntimeError("Async message queue is not initialised.")
        return self._message_queue

    def connect(self, broker_host: str, port: int = 1883) -> None:
        """Connect to an MQTT broker and start the network loop."""
        self._broker_host = broker_host
        self._broker_port = port
        self._stop_event.clear()
        self._client.connect(broker_host, port=port, keepalive=30)
        self._client.loop_start()
        if not self._connected.wait(timeout=10.0):
            raise TimeoutError(f"MQTT connection to {broker_host}:{port} timed out.")

    def publish(self, topic: str, payload_dict: Any) -> None:
        """Publish a JSON-serialisable payload to a topic."""
        payload = self._to_payload_dict(payload_dict)
        result = self._client.publish(topic, json.dumps(payload), qos=1)
        if result.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"Failed to publish to topic '{topic}': rc={result.rc}")

    def subscribe(self, topic: str, callback: Callable[[str, dict[str, Any]], None]) -> None:
        """Subscribe to a topic and register a callback for matching messages."""
        self._subscriptions[topic] = callback
        self._client.subscribe(topic, qos=1)

    def close(self) -> None:
        """Stop reconnect attempts, disconnect the client, and stop network loops."""
        self._stop_event.set()
        try:
            self._client.loop_stop()
            self._client.disconnect()
        finally:
            self._connected.clear()
            if self._async_loop is not None:
                self._async_loop.call_soon_threadsafe(self._async_loop.stop)

    def _run_async_loop(self) -> None:
        """Create a dedicated event loop for cross-thread queue delivery."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._async_loop = loop
        self._message_queue = asyncio.Queue()
        self._queue_ready.set()
        loop.run_forever()
        loop.close()

    def _enqueue_message(self, topic: str, payload: dict[str, Any]) -> None:
        """Place inbound messages onto the exposed asyncio queue."""
        if self._async_loop is None or self._message_queue is None:
            return
        future = asyncio.run_coroutine_threadsafe(
            self._message_queue.put({"topic": topic, "payload": payload}),
            self._async_loop,
        )
        future.result(timeout=2.0)

    def _on_connect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: dict[str, Any],
        rc: int,
    ) -> None:
        """Restore subscriptions after a successful connection."""
        if rc != 0:
            LOGGER.error("MQTT connection failed with rc=%s", rc)
            return
        self._connected.set()
        for topic in self._subscriptions:
            client.subscribe(topic, qos=1)
        LOGGER.info("Connected to MQTT broker at %s:%s", self._broker_host, self._broker_port)

    def _on_disconnect(self, client: mqtt.Client, userdata: Any, rc: int) -> None:
        """Trigger exponential-backoff reconnect attempts after disconnects."""
        self._connected.clear()
        if self._stop_event.is_set():
            return
        LOGGER.warning("Disconnected from MQTT broker with rc=%s", rc)
        with self._reconnect_lock:
            if self._reconnect_thread is None or not self._reconnect_thread.is_alive():
                self._reconnect_thread = threading.Thread(target=self._reconnect_loop, daemon=True)
                self._reconnect_thread.start()

    def _on_message(self, client: mqtt.Client, userdata: Any, message: mqtt.MQTTMessage) -> None:
        """Decode inbound JSON and dispatch it to callbacks and the async queue."""
        try:
            payload = json.loads(message.payload.decode("utf-8"))
        except json.JSONDecodeError:
            LOGGER.exception("Dropping non-JSON MQTT message on topic %s", message.topic)
            return

        self._enqueue_message(message.topic, payload)
        for topic_filter, callback in self._subscriptions.items():
            if mqtt.topic_matches_sub(topic_filter, message.topic):
                callback(message.topic, payload)

    def _on_publish(self, client: mqtt.Client, userdata: Any, mid: int) -> None:
        """Log publish acknowledgements for QoS 1 messages."""
        LOGGER.debug("Publish acknowledged: mid=%s", mid)

    def _reconnect_loop(self) -> None:
        """Reconnect with exponential backoff up to 30 seconds."""
        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                LOGGER.info("Attempting MQTT reconnect to %s:%s", self._broker_host, self._broker_port)
                self._client.reconnect()
                return
            except Exception:
                LOGGER.exception("MQTT reconnect attempt failed.")
                time.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)

    @staticmethod
    def _to_payload_dict(payload_dict: Any) -> dict[str, Any]:
        """Convert dataclasses or dict-like objects into plain dictionaries."""
        if is_dataclass(payload_dict):
            return asdict(payload_dict)
        if isinstance(payload_dict, dict):
            return payload_dict
        raise TypeError("Payload must be a dict or dataclass instance.")
