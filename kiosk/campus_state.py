"""Central thread-safe campus state store for the kiosk UI."""

from __future__ import annotations

import json
import threading

from dataclasses import asdict, dataclass
from typing import Any, Literal, Optional


FACULTY_AVAILABLE = "AVAILABLE"
FACULTY_BUSY = "BUSY"
ROOM_AVAILABLE_THRESHOLD = 15


@dataclass(slots=True)
class RoomState:
    """Mutable classroom state tracked by the kiosk."""

    occupancy_count: int
    capacity: int
    available: bool
    last_updated: float
    name: str = ""
    x: int = 0
    y: int = 0
    width: int = 80
    height: int = 60
    floor: str = "ground"
    wing: str = "north"
    index: int = 0
    threshold: int = ROOM_AVAILABLE_THRESHOLD


@dataclass(slots=True)
class FacultyState:
    """Faculty directory entry and current availability status."""

    name: str
    dept: str
    room: str
    status: Literal["AVAILABLE", "BUSY"] = FACULTY_AVAILABLE


class CampusState:
    """Singleton campus state shared across MQTT, logic, and UI threads."""

    _instance: Optional["CampusState"] = None
    _instance_lock = threading.Lock()

    def __new__(cls) -> "CampusState":
        """Return the singleton instance."""
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialised = False
        return cls._instance

    def __init__(self) -> None:
        """Initialise the singleton once."""
        if getattr(self, "_initialised", False):
            return
        self.rooms: dict[str, RoomState] = {}
        self.faculty: dict[str, FacultyState] = {}
        self._lock = threading.RLock()
        self._initialised = True

    def configure_rooms(self, room_layout: list[dict[str, Any]]) -> None:
        """Populate or update room metadata from a layout file."""
        with self._lock:
            for room in room_layout:
                room_id = str(room["room_id"])
                threshold = int(room.get("threshold", ROOM_AVAILABLE_THRESHOLD))
                existing = self.rooms.get(room_id)
                occupancy = existing.occupancy_count if existing is not None else int(room.get("occupancy_count", 0))
                self.rooms[room_id] = RoomState(
                    occupancy_count=occupancy,
                    capacity=int(room.get("capacity", threshold)),
                    available=occupancy < threshold,
                    last_updated=float(room.get("last_updated", 0.0)),
                    name=str(room.get("name", room_id)),
                    x=int(room.get("x", 0)),
                    y=int(room.get("y", 0)),
                    width=int(room.get("width", 80)),
                    height=int(room.get("height", 60)),
                    floor=str(room.get("floor", "ground")),
                    wing=str(room.get("wing", "north")),
                    index=int(room.get("index", 0)),
                    threshold=threshold,
                )

    def configure_faculty(self, faculty_layout: list[dict[str, Any]]) -> None:
        """Populate or update faculty metadata from a layout file."""
        with self._lock:
            for member in faculty_layout:
                faculty_id = str(member["faculty_id"])
                status = str(member.get("status", FACULTY_AVAILABLE)).upper()
                self.faculty[faculty_id] = FacultyState(
                    name=str(member.get("name", faculty_id)),
                    dept=str(member.get("dept", "General")),
                    room=str(member.get("room", "Unknown")),
                    status=FACULTY_BUSY if status == FACULTY_BUSY else FACULTY_AVAILABLE,
                )

    def update_room(self, room_id: str, count: int) -> None:
        """Update a room's occupancy and availability status."""
        with self._lock:
            room = self.rooms.get(room_id)
            if room is None:
                room = RoomState(
                    occupancy_count=0,
                    capacity=ROOM_AVAILABLE_THRESHOLD,
                    available=True,
                    last_updated=0.0,
                    name=room_id,
                )
                self.rooms[room_id] = room
            room.occupancy_count = max(0, int(count))
            room.available = room.occupancy_count < room.threshold
            room.last_updated = self._now()

    def update_faculty_status(self, faculty_id: str, status: Literal["AVAILABLE", "BUSY"] | str) -> None:
        """Update a faculty member's availability status."""
        normalised = FACULTY_BUSY if str(status).upper() == FACULTY_BUSY else FACULTY_AVAILABLE
        with self._lock:
            member = self.faculty.get(faculty_id)
            if member is None:
                self.faculty[faculty_id] = FacultyState(
                    name=faculty_id,
                    dept="General",
                    room="Unknown",
                    status=normalised,
                )
            else:
                member.status = normalised

    def snapshot(self) -> dict[str, Any]:
        """Return a serialisable snapshot for UI consumption."""
        with self._lock:
            return {
                "rooms": {room_id: asdict(state) for room_id, state in self.rooms.items()},
                "faculty": {faculty_id: asdict(state) for faculty_id, state in self.faculty.items()},
            }

    def to_json(self) -> str:
        """Serialise the current state as JSON."""
        return json.dumps(self.snapshot(), indent=2)

    @staticmethod
    def _now() -> float:
        """Return an epoch-second timestamp."""
        import time

        return time.time()
