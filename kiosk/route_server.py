"""Small local HTTP server for phone route handoff pages."""

from __future__ import annotations

import html
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse


SnapshotProvider = Callable[[], dict[str, Any]]

CW = 900
CH = 600
RW = 72
RH = 62
CORR_X1 = 195
CORR_X2 = 705
CORR_Y1 = 222
CORR_Y2 = 358
KIOSK_POINT = {"x": CW / 2, "y": CH / 2}


class RouteServer:
    """Serve a mobile-friendly selected-room route page from the kiosk laptop."""

    def __init__(self, snapshot_provider: SnapshotProvider, port: int = 8080) -> None:
        self.snapshot_provider = snapshot_provider
        self.port = port
        self.host = "0.0.0.0"
        self.lan_ip = get_lan_ip()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        return f"http://{self.lan_ip}:{self.port}"

    def route_url(self, room_id: str) -> str:
        return f"{self.base_url}/route?room={room_id}"

    def start(self) -> None:
        provider = self.snapshot_provider

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - stdlib callback name
                parsed = urlparse(self.path)
                if parsed.path == "/health":
                    self._send_json({"ok": True})
                    return
                if parsed.path != "/route":
                    self.send_response(302)
                    self.send_header("Location", "/route")
                    self.end_headers()
                    return
                query = parse_qs(parsed.query)
                room_id = query.get("room", [""])[0]
                snapshot = provider()
                rooms = snapshot.get("rooms", {})
                if not room_id and rooms:
                    room_id = next(iter(rooms))
                room = rooms.get(room_id, {})
                page = render_route_page(room_id, room, snapshot)
                payload = page.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, fmt: str, *args: object) -> None:
                return

            def _send_json(self, data: dict[str, Any]) -> None:
                payload = json.dumps(data).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self._httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name="route-server")
        self._thread.start()

    def close(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)


def get_lan_ip() -> str:
    """Return the LAN IP phones should use to reach the laptop."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def render_route_page(room_id: str, room: dict[str, Any], snapshot: dict[str, Any]) -> str:
    name = html.escape(str(room.get("name", room_id or "Selected room")))
    floor = html.escape(str(room.get("floor", "ground")).title())
    wing = html.escape(str(room.get("wing", "north")).title())
    count = int(room.get("occupancy_count", 0) or 0)
    capacity = int(room.get("capacity", 30) or 30)
    available = bool(room.get("available", True))
    status = "Available" if available else "Occupied"
    route_data = routes_for_room(room)
    primary_route = route_data[0] if route_data else {"pts": [], "label": "Route unavailable", "dist": 0}
    route = route_instructions(name, wing, primary_route)
    map_svg = render_route_svg(room_id, room, snapshot, primary_route)
    faculty = snapshot.get("faculty", {})
    faculty_rows = "".join(
        f"<li><b>{html.escape(str(v.get('name', k)))}</b><span>{html.escape(str(v.get('room', 'Unknown')))} - {html.escape(str(v.get('status', 'AVAILABLE')))}</span></li>"
        for k, v in faculty.items()
    )
    return f"""<!doctype html>
<html lang='en'>
<head>
<meta charset='utf-8'>
<meta name='viewport' content='width=device-width, initial-scale=1'>
<title>{name} route</title>
<style>
body{{margin:0;font-family:Arial,sans-serif;background:#0f1117;color:#dce7f7;}}
main{{padding:22px;max-width:620px;margin:auto;}}
.card{{background:#161b27;border:1px solid #2a3040;border-radius:18px;padding:18px;margin:14px 0;}}
h1{{font-size:32px;margin:0 0 8px;}} .pill{{display:inline-block;padding:7px 12px;border-radius:999px;font-weight:700;background:{'#12351b' if available else '#3a1515'};color:{'#68d36d' if available else '#ff7777'};}}
.route{{font-size:20px;line-height:1.55;}} .map{{border-radius:16px;background:#0f1117;overflow:hidden;border:1px solid #378ADD;}}
.meta{{color:#9fb0c9;font-size:14px;margin-top:8px;}}
ol{{padding-left:22px;margin:0;}} ol li{{padding:8px 0;color:#dce7f7;}}
.faculty-list{{list-style:none;padding:0;margin:0;}} .faculty-list li{{display:flex;justify-content:space-between;border-top:1px solid #2a3040;padding:10px 0;color:#9fb0c9;gap:14px;}}
</style>
</head>
<body><main>
<div class='card'><h1>{name}</h1><span class='pill'>{status}</span></div>
<div class='card'><p>Floor: <b>{floor}</b></p><p>Wing: <b>{wing}</b></p><p>Occupancy: <b>{count} / {capacity}</b></p></div>
<div class='card'><div class='map'>{map_svg}</div><div class='meta'>{html.escape(primary_route['label'])} - {int(primary_route['dist'])} units</div></div>
<div class='card route'>{route}</div>
<div class='card'><h2>Faculty status</h2><ul class='faculty-list'>{faculty_rows}</ul></div>
</main></body></html>"""


def room_rect(room: dict[str, Any]) -> dict[str, float]:
    wing = str(room.get("wing", "north"))
    idx = int(room.get("index", 0))
    if wing in ("north", "south"):
        start_x = (CW - (5 * (RW + 6) - 6)) / 2
        return {"x": start_x + idx * (RW + 6), "y": 80 if wing == "north" else 460, "w": RW, "h": RH}
    start_y = (CH - (4 * (RH + 6) - 6)) / 2
    return {"x": 60 if wing == "west" else 772 - RW, "y": start_y + idx * (RH + 6), "w": RW, "h": RH}


def corridor_entry(rc: dict[str, float], wing: str) -> dict[str, float]:
    if wing == "north":
        return {"x": rc["x"] + rc["w"] / 2, "y": CORR_Y1}
    if wing == "south":
        return {"x": rc["x"] + rc["w"] / 2, "y": CORR_Y2}
    if wing == "west":
        return {"x": CORR_X1, "y": rc["y"] + rc["h"] / 2}
    return {"x": CORR_X2, "y": rc["y"] + rc["h"] / 2}


def routes_for_room(room: dict[str, Any]) -> list[dict[str, Any]]:
    if not room:
        return []
    rc = room_rect(room)
    wing = str(room.get("wing", "north"))
    entry = corridor_entry(rc, wing)
    k = KIOSK_POINT
    room_entry = {"x": rc["x"] + rc["w"] / 2, "y": rc["y"] + rc["h"] / 2}
    if wing == "north":
        room_entry = {"x": rc["x"] + rc["w"] / 2, "y": rc["y"] + rc["h"]}
        raw = [([k, {"x": k["x"], "y": CORR_Y1}, {"x": entry["x"], "y": CORR_Y1}, room_entry], "Center to North corridor")]
    elif wing == "south":
        room_entry = {"x": rc["x"] + rc["w"] / 2, "y": rc["y"]}
        raw = [([k, {"x": k["x"], "y": CORR_Y2}, {"x": entry["x"], "y": CORR_Y2}, room_entry], "Center to South corridor")]
    elif wing == "west":
        room_entry = {"x": rc["x"] + rc["w"], "y": rc["y"] + rc["h"] / 2}
        raw = [([k, {"x": CORR_X1, "y": k["y"]}, {"x": CORR_X1, "y": entry["y"]}, room_entry], "Direct to West corridor")]
    else:
        room_entry = {"x": rc["x"], "y": rc["y"] + rc["h"] / 2}
        raw = [([k, {"x": CORR_X2, "y": k["y"]}, {"x": CORR_X2, "y": entry["y"]}, room_entry], "Direct to East corridor")]
    routes = []
    for pts, label in raw:
        dist = 0.0
        for i in range(1, len(pts)):
            dist += ((pts[i]["x"] - pts[i - 1]["x"]) ** 2 + (pts[i]["y"] - pts[i - 1]["y"]) ** 2) ** 0.5
        routes.append({"pts": pts, "label": label, "dist": round(dist)})
    return routes


def route_instructions(name: str, wing: str, route: dict[str, Any]) -> str:
    wing_label = html.escape(wing)
    name_label = html.escape(name)
    steps = [
        "Start at the red YOU marker in the center kiosk area.",
        f"Follow the blue highlighted path through the corridor toward the {wing_label} wing.",
        f"Stop at the highlighted room block and enter {name_label}.",
    ]
    return "<ol>" + "".join(f"<li>{step}</li>" for step in steps) + "</ol>"


def render_route_svg(room_id: str, room: dict[str, Any], snapshot: dict[str, Any], route: dict[str, Any]) -> str:
    floor = str(room.get("floor", "ground"))
    rooms = snapshot.get("rooms", {})
    room_shapes = []
    for rid, candidate in rooms.items():
        if str(candidate.get("floor", "ground")) != floor:
            continue
        rc = room_rect(candidate)
        selected = str(rid) == str(room_id)
        fill = "#2a2200" if selected else "#16222f"
        stroke = "#ffd600" if selected else "#3a5068"
        label = html.escape(str(rid))
        room_shapes.append(
            f"<rect x='{rc['x']:.1f}' y='{rc['y']:.1f}' width='{rc['w']:.1f}' height='{rc['h']:.1f}' rx='8' fill='{fill}' stroke='{stroke}' stroke-width='3'/>"
            f"<text x='{rc['x'] + rc['w'] / 2:.1f}' y='{rc['y'] + 36:.1f}' text-anchor='middle' fill='#e8f0fb' font-size='18' font-weight='700'>{label}</text>"
        )
    points = " ".join(f"{p['x']:.1f},{p['y']:.1f}" for p in route.get("pts", []))
    return f"""
<svg viewBox='0 0 {CW} {CH}' width='100%' role='img' aria-label='Route map to {html.escape(room_id)}'>
  <rect width='{CW}' height='{CH}' fill='#0f1117'/>
  <rect x='{CORR_X1}' y='{CORR_Y1}' width='{CORR_X2 - CORR_X1}' height='{CORR_Y2 - CORR_Y1}' rx='8' fill='#1a2a42' stroke='#378add' stroke-width='3'/>
  {''.join(room_shapes)}
  <polyline points='{points}' fill='none' stroke='#378add' stroke-width='12' stroke-linecap='round' stroke-linejoin='round'/>
  <polyline points='{points}' fill='none' stroke='#f39f27' stroke-width='4' stroke-linecap='round' stroke-linejoin='round'/>
  <circle cx='{KIOSK_POINT['x']}' cy='{KIOSK_POINT['y']}' r='22' fill='#e24b4b'/>
  <text x='{KIOSK_POINT['x']}' y='{KIOSK_POINT['y'] + 6}' text-anchor='middle' fill='white' font-size='13' font-weight='700'>YOU</text>
</svg>"""
