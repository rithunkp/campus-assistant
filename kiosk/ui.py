"""Pygame-based kiosk user interface for the smart campus system."""

from __future__ import annotations

import queue
import threading
import time

from dataclasses import dataclass
from typing import Any, Optional

import cv2
import numpy as np
import pygame
import pyttsx3

from kiosk.gesture_engine import (
    FIST,
    OPEN_PALM,
    PEACE_SIGN,
    POINT_DOWN,
    POINT_UP,
    SWIPE_LEFT,
    SWIPE_RIGHT,
    GestureResult,
)


HOME = "HOME"
MAP = "MAP"
CLASSROOMS = "CLASSROOMS"
FACULTY = "FACULTY"
MEETING_SENT = "MEETING_SENT"
ACCESSIBILITY = "ACCESSIBILITY"

PAGES = [HOME, MAP, CLASSROOMS, FACULTY, ACCESSIBILITY]
FPS = 30
MAP_CANVAS_WIDTH = 800
MAP_CANVAS_HEIGHT = 600


@dataclass(slots=True)
class GestureGuideItem:
    """Simple UI model describing a gesture icon and text label."""

    gesture_name: str
    label: str


class KioskUI:
    """Pygame front end that renders campus state and reacts to gestures."""

    ROUTING_TABLE: dict[str, dict[str, str]] = {
        HOME: {
            OPEN_PALM: MAP,
            FIST: CLASSROOMS,
            SWIPE_LEFT: ACCESSIBILITY,
            SWIPE_RIGHT: MAP,
            POINT_DOWN: FACULTY,
        },
        MAP: {
            OPEN_PALM: HOME,
            SWIPE_LEFT: HOME,
            SWIPE_RIGHT: CLASSROOMS,
            FIST: CLASSROOMS,
        },
        CLASSROOMS: {
            OPEN_PALM: HOME,
            SWIPE_LEFT: MAP,
            SWIPE_RIGHT: FACULTY,
            POINT_UP: "SCROLL_UP",
            POINT_DOWN: "SCROLL_DOWN",
        },
        FACULTY: {
            OPEN_PALM: HOME,
            SWIPE_LEFT: CLASSROOMS,
            SWIPE_RIGHT: ACCESSIBILITY,
            POINT_UP: "CURSOR_UP",
            POINT_DOWN: "CURSOR_DOWN",
            PEACE_SIGN: "SEND_REQUEST",
        },
        ACCESSIBILITY: {
            OPEN_PALM: HOME,
            SWIPE_LEFT: FACULTY,
            FIST: "TOGGLE_ACCESSIBILITY",
        },
        MEETING_SENT: {
            OPEN_PALM: HOME,
        },
    }

    def __init__(
        self,
        room_layout: list[dict[str, Any]],
        faculty_layout: list[dict[str, Any]],
        accessibility_enabled: bool = False,
        width: int = 1920,
        height: int = 1080,
    ) -> None:
        """Initialise pygame, fonts, queues, and UI state."""
        pygame.init()
        pygame.font.init()
        self.width = width
        self.height = height
        self.screen = pygame.display.set_mode((width, height))
        pygame.display.set_caption("Gesture-Controlled Smart Campus Assistant")
        self.clock = pygame.time.Clock()
        self.running = False
        self.current_page = HOME
        self.previous_page = HOME
        self.accessibility_enabled = accessibility_enabled
        self.gesture_queue: "queue.Queue[GestureResult]" = queue.Queue()
        self.state_queue: "queue.Queue[dict[str, Any]]" = queue.Queue()
        self.action_queue: "queue.Queue[dict[str, Any]]" = queue.Queue()
        self._webcam_lock = threading.Lock()
        self._webcam_frame: Optional[np.ndarray] = None
        self._state_snapshot = {
            "rooms": {str(room["room_id"]): self._build_room_snapshot(room) for room in room_layout},
            "faculty": {str(member["faculty_id"]): self._build_faculty_snapshot(member) for member in faculty_layout},
        }
        self._room_order = [str(room["room_id"]) for room in room_layout]
        self._faculty_order = [str(member["faculty_id"]) for member in faculty_layout]
        self._classrooms_scroll_px = 0
        self._faculty_index = 0
        self._meeting_sent_deadline = 0.0
        self._gesture_guides = [
            GestureGuideItem(OPEN_PALM, "Home / Map"),
            GestureGuideItem(FIST, "Select"),
            GestureGuideItem(SWIPE_LEFT, "Previous Page"),
            GestureGuideItem(SWIPE_RIGHT, "Next Page"),
            GestureGuideItem(POINT_UP, "Scroll Up"),
            GestureGuideItem(POINT_DOWN, "Scroll Down"),
            GestureGuideItem(PEACE_SIGN, "Request Meeting"),
        ]

        base_size = 32 if not accessibility_enabled else 42
        self.font_small = pygame.font.SysFont("segoeui", base_size)
        self.font_body = pygame.font.SysFont("segoeui", base_size + 10)
        self.font_heading = pygame.font.SysFont("segoeui", base_size + 34, bold=True)
        self.font_logo = pygame.font.SysFont("segoeui", base_size + 60, bold=True)
        self.tts_engine = pyttsx3.init()
        self._tts_queue: "queue.Queue[str]" = queue.Queue()
        self._tts_thread = threading.Thread(target=self._tts_worker, daemon=True)
        self._tts_thread.start()

    def run(self, stop_event: threading.Event) -> None:
        """Run the pygame loop until the user closes the window or stop_event is set."""
        self.running = True
        self._announce_page()
        while self.running and not stop_event.is_set():
            self._process_pygame_events(stop_event)
            self._process_external_queues()
            self._update_timers()
            self._render()
            pygame.display.flip()
            self.clock.tick(FPS)

        self.running = False
        pygame.quit()

    def update_webcam_frame(self, frame_bgr: Optional[np.ndarray]) -> None:
        """Update the webcam thumbnail shown in the bottom-right corner."""
        if frame_bgr is None:
            return
        with self._webcam_lock:
            self._webcam_frame = frame_bgr.copy()

    def push_state_snapshot(self, snapshot: dict[str, Any]) -> None:
        """Queue a new campus-state snapshot for rendering."""
        self.state_queue.put(snapshot)

    def push_gesture(self, result: GestureResult) -> None:
        """Queue a stable gesture result from the gesture engine."""
        self.gesture_queue.put(result)

    def _process_pygame_events(self, stop_event: threading.Event) -> None:
        """Handle native pygame window events."""
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                stop_event.set()
                self.running = False

    def _process_external_queues(self) -> None:
        """Drain state and gesture queues without blocking the render loop."""
        while True:
            try:
                snapshot = self.state_queue.get_nowait()
            except queue.Empty:
                break
            self._state_snapshot = snapshot

        while True:
            try:
                gesture = self.gesture_queue.get_nowait()
            except queue.Empty:
                break
            self._handle_gesture(gesture)

    def _update_timers(self) -> None:
        """Apply auto-return behaviour for the meeting confirmation page."""
        if self.current_page == MEETING_SENT and time.time() >= self._meeting_sent_deadline:
            self._set_page(HOME)

    def _handle_gesture(self, gesture: GestureResult) -> None:
        """Translate a gesture into page routing or contextual UI actions."""
        route = self.ROUTING_TABLE.get(self.current_page, {}).get(gesture.gesture_name)
        if route is None:
            if gesture.gesture_name == OPEN_PALM:
                self._set_page(HOME)
            return

        if route in PAGES:
            self._set_page(route)
            return

        if route == "SCROLL_UP":
            self._classrooms_scroll_px = max(0, self._classrooms_scroll_px - 180)
        elif route == "SCROLL_DOWN":
            self._classrooms_scroll_px += 180
        elif route == "CURSOR_UP":
            self._faculty_index = max(0, self._faculty_index - 1)
        elif route == "CURSOR_DOWN":
            self._faculty_index = min(max(len(self._faculty_order) - 1, 0), self._faculty_index + 1)
        elif route == "SEND_REQUEST":
            self._send_request_for_selected_faculty()
        elif route == "TOGGLE_ACCESSIBILITY":
            self.accessibility_enabled = not self.accessibility_enabled
            self._tts_queue.put(
                "Accessibility mode enabled." if self.accessibility_enabled else "Accessibility mode disabled."
            )

    def _send_request_for_selected_faculty(self) -> None:
        """Queue a faculty-meeting request for the currently highlighted faculty member."""
        if not self._faculty_order:
            return
        faculty_id = self._faculty_order[self._faculty_index]
        faculty_state = self._state_snapshot["faculty"].get(faculty_id, {})
        self.action_queue.put(
            {
                "type": "faculty_request",
                "faculty_id": faculty_id,
                "student_msg": f"Meeting request at kiosk for {faculty_state.get('name', faculty_id)}",
                "ts": int(time.time() * 1000),
            }
        )
        self._meeting_sent_deadline = time.time() + 3.0
        self._set_page(MEETING_SENT)

    def _set_page(self, page: str) -> None:
        """Switch pages while preserving the previous page for navigation context."""
        if page == self.current_page:
            return
        self.previous_page = self.current_page
        self.current_page = page
        self._announce_page()

    def _announce_page(self) -> None:
        """Send a spoken accessibility summary for the active page."""
        if not self.accessibility_enabled:
            return
        summaries = {
            HOME: "Home screen. Gesture guide is visible.",
            MAP: "Campus map screen. Room colours show live availability.",
            CLASSROOMS: "Classroom directory. Use pointing gestures to scroll.",
            FACULTY: "Faculty directory. Use peace sign to send a meeting request.",
            MEETING_SENT: "Meeting request sent successfully.",
            ACCESSIBILITY: "Accessibility settings screen.",
        }
        self._tts_queue.put(summaries.get(self.current_page, self.current_page))

    def _render(self) -> None:
        """Render the active page plus the common webcam overlay."""
        self.screen.fill((240, 245, 250))
        self._draw_header()
        if self.current_page == HOME:
            self._draw_home_page()
        elif self.current_page == MAP:
            self._draw_map_page()
        elif self.current_page == CLASSROOMS:
            self._draw_classrooms_page()
        elif self.current_page == FACULTY:
            self._draw_faculty_page()
        elif self.current_page == MEETING_SENT:
            self._draw_meeting_sent_page()
        elif self.current_page == ACCESSIBILITY:
            self._draw_accessibility_page()
        self._draw_webcam_thumbnail()

    def _draw_header(self) -> None:
        """Draw the persistent top banner with app title and page name."""
        pygame.draw.rect(self.screen, (20, 58, 90), pygame.Rect(0, 0, self.width, 110))
        title = self.font_heading.render("Smart Campus Assistance System", True, (255, 255, 255))
        page = self.font_body.render(self.current_page.replace("_", " "), True, (220, 240, 255))
        self.screen.blit(title, (40, 22))
        self.screen.blit(page, (44, 68))

    def _draw_home_page(self) -> None:
        """Render the home page with logo and gesture quick-reference cards."""
        logo = self.font_logo.render("CampusAssist", True, (20, 58, 90))
        tagline = self.font_body.render("Gesture-driven navigation for campus visitors", True, (40, 80, 110))
        self.screen.blit(logo, (70, 150))
        self.screen.blit(tagline, (76, 240))

        panel = pygame.Rect(60, 320, self.width - 120, 520)
        pygame.draw.rect(self.screen, (255, 255, 255), panel, border_radius=24)
        pygame.draw.rect(self.screen, (212, 226, 236), panel, width=2, border_radius=24)
        heading = self.font_heading.render("Gesture Guide", True, (18, 40, 60))
        self.screen.blit(heading, (90, 350))

        for index, item in enumerate(self._gesture_guides):
            col = index % 3
            row = index // 3
            card = pygame.Rect(90 + col * 560, 430 + row * 160, 500, 120)
            pygame.draw.rect(self.screen, (231, 239, 244), card, border_radius=20)
            pygame.draw.rect(self.screen, (180, 196, 208), card, width=2, border_radius=20)
            self._draw_gesture_icon(item.gesture_name, (card.x + 32, card.y + 30))
            text = self.font_body.render(item.label, True, (34, 54, 74))
            gesture_text = self.font_small.render(item.gesture_name, True, (88, 108, 126))
            self.screen.blit(text, (card.x + 110, card.y + 32))
            self.screen.blit(gesture_text, (card.x + 110, card.y + 74))

    def _draw_map_page(self) -> None:
        """Render a drawn campus map with live room occupancy colours."""
        frame = pygame.Rect(120, 180, 1000, 720)
        pygame.draw.rect(self.screen, (255, 255, 255), frame, border_radius=26)
        pygame.draw.rect(self.screen, (200, 214, 225), frame, width=2, border_radius=26)
        canvas = pygame.Rect(frame.x + 80, frame.y + 60, MAP_CANVAS_WIDTH, MAP_CANVAS_HEIGHT)
        pygame.draw.rect(self.screen, (236, 244, 238), canvas, border_radius=18)
        pygame.draw.lines(
            self.screen,
            (164, 188, 202),
            False,
            [
                (canvas.x + 40, canvas.y + 280),
                (canvas.x + 300, canvas.y + 280),
                (canvas.x + 300, canvas.y + 110),
                (canvas.x + 640, canvas.y + 110),
                (canvas.x + 640, canvas.y + 460),
                (canvas.x + 220, canvas.y + 460),
            ],
            18,
        )

        for room_id in self._room_order:
            room = self._state_snapshot["rooms"].get(room_id)
            if room is None:
                continue
            color = (76, 175, 80) if room["available"] else (210, 75, 70)
            rect = pygame.Rect(
                canvas.x + int(room.get("x", 0)),
                canvas.y + int(room.get("y", 0)),
                int(room.get("width", 80)),
                int(room.get("height", 60)),
            )
            pygame.draw.rect(self.screen, color, rect, border_radius=14)
            pygame.draw.rect(self.screen, (255, 255, 255), rect, width=2, border_radius=14)
            room_label = self.font_small.render(room.get("name", room_id), True, (255, 255, 255))
            self.screen.blit(room_label, (rect.x + 12, rect.y + 10))

        pin_base = (canvas.x + 120, canvas.y + 525)
        pygame.draw.circle(self.screen, (28, 100, 170), pin_base, 22)
        pygame.draw.polygon(
            self.screen,
            (28, 100, 170),
            [(pin_base[0] - 12, pin_base[1] + 12), (pin_base[0] + 12, pin_base[1] + 12), (pin_base[0], pin_base[1] + 48)],
        )
        pin_text = self.font_small.render("You are here", True, (28, 100, 170))
        self.screen.blit(pin_text, (pin_base[0] + 34, pin_base[1] - 10))

        legend_title = self.font_body.render("Availability Legend", True, (30, 60, 84))
        self.screen.blit(legend_title, (1240, 240))
        self._draw_legend_chip(1240, 320, (76, 175, 80), "Available (< 5 occupants)")
        self._draw_legend_chip(1240, 390, (210, 75, 70), "Occupied (5 or more)")

    def _draw_classrooms_page(self) -> None:
        """Render a scrollable grid of room cards with occupancy badges."""
        title = self.font_heading.render("Classrooms", True, (22, 52, 74))
        self.screen.blit(title, (80, 150))
        viewport = pygame.Rect(70, 220, self.width - 220, self.height - 320)
        pygame.draw.rect(self.screen, (255, 255, 255), viewport, border_radius=24)

        card_width = 380
        card_height = 190
        gap = 30
        columns = 4
        total_rows = max((len(self._room_order) + columns - 1) // columns, 1)
        content_height = total_rows * (card_height + gap)
        max_scroll = max(0, content_height - viewport.height + 40)
        self._classrooms_scroll_px = min(self._classrooms_scroll_px, max_scroll)

        card_surface = pygame.Surface((viewport.width, max(content_height + 40, viewport.height)), pygame.SRCALPHA)
        for index, room_id in enumerate(self._room_order):
            room = self._state_snapshot["rooms"].get(room_id)
            if room is None:
                continue
            row = index // columns
            col = index % columns
            x = 25 + col * (card_width + gap)
            y = 25 + row * (card_height + gap)
            rect = pygame.Rect(x, y, card_width, card_height)
            available = room["available"]
            accent = (76, 175, 80) if available else (210, 75, 70)
            pygame.draw.rect(card_surface, (245, 249, 252), rect, border_radius=18)
            pygame.draw.rect(card_surface, accent, pygame.Rect(rect.x, rect.y, 16, rect.height), border_radius=18)
            name = self.font_body.render(room.get("name", room_id), True, (24, 46, 66))
            badge = self.font_small.render(f"{room['occupancy_count']} in room", True, (255, 255, 255))
            badge_rect = pygame.Rect(rect.right - 160, rect.y + 20, 130, 42)
            pygame.draw.rect(card_surface, accent, badge_rect, border_radius=18)
            details = self.font_small.render(
                f"Capacity: {room['capacity']}  |  Updated: {time.strftime('%H:%M:%S', time.localtime(room['last_updated'] or time.time()))}",
                True,
                (88, 108, 124),
            )
            state_text = self.font_body.render("Available" if available else "Busy", True, accent)
            card_surface.blit(name, (rect.x + 36, rect.y + 24))
            card_surface.blit(details, (rect.x + 36, rect.y + 92))
            card_surface.blit(state_text, (rect.x + 36, rect.y + 132))
            card_surface.blit(badge, (badge_rect.x + 18, badge_rect.y + 9))

        self.screen.set_clip(viewport)
        self.screen.blit(card_surface, (viewport.x, viewport.y - self._classrooms_scroll_px))
        self.screen.set_clip(None)

    def _draw_faculty_page(self) -> None:
        """Render the faculty directory with a highlighted selection row."""
        title = self.font_heading.render("Faculty Directory", True, (22, 52, 74))
        subtitle = self.font_small.render("Use POINT_UP / POINT_DOWN to change selection. PEACE_SIGN sends a request.", True, (76, 96, 112))
        self.screen.blit(title, (80, 150))
        self.screen.blit(subtitle, (84, 210))

        start_y = 280
        row_height = 110
        for index, faculty_id in enumerate(self._faculty_order):
            faculty = self._state_snapshot["faculty"].get(faculty_id)
            if faculty is None:
                continue
            rect = pygame.Rect(90, start_y + index * row_height, self.width - 320, 88)
            is_selected = index == self._faculty_index
            bg = (220, 238, 252) if is_selected else (255, 255, 255)
            border = (30, 90, 160) if is_selected else (212, 224, 232)
            status_color = (76, 175, 80) if faculty["status"] == "AVAILABLE" else (210, 75, 70)
            pygame.draw.rect(self.screen, bg, rect, border_radius=18)
            pygame.draw.rect(self.screen, border, rect, width=2, border_radius=18)
            name = self.font_body.render(faculty["name"], True, (20, 42, 64))
            meta = self.font_small.render(f"{faculty['dept']}  |  Room {faculty['room']}", True, (82, 98, 116))
            status = self.font_small.render(faculty["status"], True, (255, 255, 255))
            status_rect = pygame.Rect(rect.right - 170, rect.y + 22, 128, 42)
            pygame.draw.rect(self.screen, status_color, status_rect, border_radius=16)
            self.screen.blit(name, (rect.x + 28, rect.y + 16))
            self.screen.blit(meta, (rect.x + 28, rect.y + 50))
            self.screen.blit(status, (status_rect.x + 24, status_rect.y + 8))

    def _draw_meeting_sent_page(self) -> None:
        """Render the meeting-sent confirmation page."""
        panel = pygame.Rect(330, 250, self.width - 660, self.height - 500)
        pygame.draw.rect(self.screen, (255, 255, 255), panel, border_radius=30)
        pygame.draw.rect(self.screen, (102, 187, 106), panel, width=4, border_radius=30)
        badge_center = (self.width // 2, 420)
        pygame.draw.circle(self.screen, (102, 187, 106), badge_center, 60)
        pygame.draw.lines(
            self.screen,
            (255, 255, 255),
            False,
            [(badge_center[0] - 24, badge_center[1] + 4), (badge_center[0] - 4, badge_center[1] + 24), (badge_center[0] + 28, badge_center[1] - 18)],
            8,
        )
        title = self.font_heading.render("Meeting Request Sent", True, (34, 66, 52))
        desc = self.font_body.render("The selected faculty member has been notified.", True, (66, 88, 78))
        auto = self.font_small.render("Returning to HOME automatically in 3 seconds.", True, (92, 108, 100))
        self.screen.blit(title, (panel.centerx - title.get_width() // 2, 530))
        self.screen.blit(desc, (panel.centerx - desc.get_width() // 2, 610))
        self.screen.blit(auto, (panel.centerx - auto.get_width() // 2, 680))

    def _draw_accessibility_page(self) -> None:
        """Render the accessibility settings page with large-text indicator."""
        title = self.font_heading.render("Accessibility", True, (22, 52, 74))
        status = self.font_body.render(
            f"Large Text + Text To Speech: {'ON' if self.accessibility_enabled else 'OFF'}",
            True,
            (20, 82, 130),
        )
        hint = self.font_small.render("Use FIST on this page to toggle accessibility mode.", True, (84, 100, 116))
        sample = self.font_logo.render("Readable campus guidance", True, (20, 58, 90))
        self.screen.blit(title, (90, 170))
        self.screen.blit(status, (94, 270))
        self.screen.blit(hint, (96, 340))
        self.screen.blit(sample, (94, 480))

    def _draw_webcam_thumbnail(self) -> None:
        """Draw the most recent webcam frame in the bottom-right corner."""
        with self._webcam_lock:
            frame = None if self._webcam_frame is None else self._webcam_frame.copy()
        if frame is None:
            return
        thumbnail = cv2.resize(frame, (160, 120))
        thumbnail = cv2.cvtColor(thumbnail, cv2.COLOR_BGR2RGB)
        surface = pygame.image.frombuffer(thumbnail.tobytes(), thumbnail.shape[1::-1], "RGB")
        border_rect = pygame.Rect(self.width - 200, self.height - 170, 180, 140)
        pygame.draw.rect(self.screen, (18, 34, 48), border_rect, border_radius=18)
        self.screen.blit(surface, (self.width - 190, self.height - 160))

    def _draw_gesture_icon(self, gesture_name: str, position: tuple[int, int]) -> None:
        """Draw a lightweight icon for a gesture guide card."""
        x, y = position
        if gesture_name == OPEN_PALM:
            pygame.draw.circle(self.screen, (20, 82, 130), (x + 22, y + 22), 18, width=3)
            pygame.draw.line(self.screen, (20, 82, 130), (x + 22, y + 5), (x + 22, y - 15), 3)
            pygame.draw.line(self.screen, (20, 82, 130), (x + 10, y + 8), (x + 2, y - 10), 3)
            pygame.draw.line(self.screen, (20, 82, 130), (x + 34, y + 8), (x + 42, y - 10), 3)
        elif gesture_name == FIST:
            pygame.draw.rect(self.screen, (20, 82, 130), pygame.Rect(x + 4, y + 6, 38, 34), border_radius=10)
        elif gesture_name == SWIPE_LEFT:
            pygame.draw.line(self.screen, (20, 82, 130), (x + 42, y + 22), (x + 4, y + 22), 5)
            pygame.draw.polygon(self.screen, (20, 82, 130), [(x + 8, y + 8), (x + 8, y + 36), (x - 8, y + 22)])
        elif gesture_name == SWIPE_RIGHT:
            pygame.draw.line(self.screen, (20, 82, 130), (x + 2, y + 22), (x + 40, y + 22), 5)
            pygame.draw.polygon(self.screen, (20, 82, 130), [(x + 36, y + 8), (x + 36, y + 36), (x + 52, y + 22)])
        elif gesture_name == POINT_UP:
            pygame.draw.line(self.screen, (20, 82, 130), (x + 22, y + 40), (x + 22, y - 2), 5)
            pygame.draw.polygon(self.screen, (20, 82, 130), [(x + 8, y + 10), (x + 36, y + 10), (x + 22, y - 10)])
        elif gesture_name == POINT_DOWN:
            pygame.draw.line(self.screen, (20, 82, 130), (x + 22, y), (x + 22, y + 42), 5)
            pygame.draw.polygon(self.screen, (20, 82, 130), [(x + 8, y + 30), (x + 36, y + 30), (x + 22, y + 50)])
        elif gesture_name == PEACE_SIGN:
            pygame.draw.line(self.screen, (20, 82, 130), (x + 18, y + 42), (x + 12, y - 2), 5)
            pygame.draw.line(self.screen, (20, 82, 130), (x + 30, y + 42), (x + 36, y - 2), 5)

    def _draw_legend_chip(self, x: int, y: int, color: tuple[int, int, int], text: str) -> None:
        """Draw a legend row for the map screen."""
        pygame.draw.circle(self.screen, color, (x + 12, y + 12), 12)
        label = self.font_small.render(text, True, (36, 56, 78))
        self.screen.blit(label, (x + 36, y + 2))

    def _tts_worker(self) -> None:
        """Speak queued text without blocking the render loop."""
        while True:
            text = self._tts_queue.get()
            try:
                self.tts_engine.say(text)
                self.tts_engine.runAndWait()
            except Exception:
                pass

    @staticmethod
    def _build_room_snapshot(room: dict[str, Any]) -> dict[str, Any]:
        """Create a room snapshot structure from layout metadata."""
        occupancy = int(room.get("occupancy_count", 0))
        return {
            "occupancy_count": occupancy,
            "capacity": int(room.get("capacity", 5)),
            "available": occupancy < 5,
            "last_updated": float(room.get("last_updated", time.time())),
            "name": str(room.get("name", room["room_id"])),
            "x": int(room.get("x", 0)),
            "y": int(room.get("y", 0)),
            "width": int(room.get("width", 80)),
            "height": int(room.get("height", 60)),
        }

    @staticmethod
    def _build_faculty_snapshot(member: dict[str, Any]) -> dict[str, Any]:
        """Create a faculty snapshot structure from layout metadata."""
        return {
            "name": str(member.get("name", member["faculty_id"])),
            "dept": str(member.get("dept", "General")),
            "room": str(member.get("room", "Unknown")),
            "status": str(member.get("status", "AVAILABLE")),
        }
