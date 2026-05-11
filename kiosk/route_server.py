"""Small local HTTP server for phone route handoff pages."""

from __future__ import annotations

import html
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse


SnapshotProvider = Callable[[], dict[str, Any]]
FacultyStatusUpdater = Callable[[str, str], None]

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

    def __init__(self, snapshot_provider: SnapshotProvider, port: int = 8080, faculty_status_updater: FacultyStatusUpdater | None = None) -> None:
        self.snapshot_provider = snapshot_provider
        self.faculty_status_updater = faculty_status_updater
        self.port = port
        self.host = "0.0.0.0"
        self.lan_ip = get_lan_ip()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._faculty_requests: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

    @property
    def base_url(self) -> str:
        return f"http://{self.lan_ip}:{self.port}"

    def route_url(self, room_id: str) -> str:
        return f"{self.base_url}/route?room={room_id}"

    def faculty_url(self, faculty_id: str) -> str:
        return f"{self.base_url}/faculty?faculty={faculty_id}"

    def record_faculty_request(self, faculty_id: str, student_msg: str, ts: int) -> None:
        with self._lock:
            self._faculty_requests[faculty_id] = {
                "faculty_id": faculty_id,
                "student_msg": student_msg,
                "ts": ts,
                "received_at": time.time(),
                "active": True,
            }

    def clear_faculty_request(self, faculty_id: str) -> None:
        with self._lock:
            request = self._faculty_requests.get(faculty_id)
            if request is not None:
                request["active"] = False

    def faculty_request_snapshot(self, faculty_id: str) -> dict[str, Any] | None:
        with self._lock:
            request = self._faculty_requests.get(faculty_id)
            return dict(request) if request is not None else None

    def start(self) -> None:
        provider = self.snapshot_provider
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - stdlib callback name
                parsed = urlparse(self.path)
                if parsed.path == "/health":
                    self._send_json({"ok": True})
                    return
                if parsed.path == "/api/faculty":
                    query = parse_qs(parsed.query)
                    faculty_id = query.get("faculty", [""])[0]
                    self._send_json(build_faculty_payload(provider(), server.faculty_request_snapshot(faculty_id), faculty_id))
                    return
                if parsed.path == "/faculty":
                    query = parse_qs(parsed.query)
                    faculty_id = query.get("faculty", [""])[0]
                    snapshot = provider()
                    faculty = snapshot.get("faculty", {})
                    if not faculty_id and faculty:
                        faculty_id = next(iter(faculty))
                    page = render_faculty_page(faculty_id, faculty.get(faculty_id, {}), server.base_url)
                    payload = page.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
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

            def do_POST(self) -> None:  # noqa: N802 - stdlib callback name
                parsed = urlparse(self.path)
                if parsed.path != "/api/faculty/status":
                    self.send_error(404)
                    return
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw_body = self.rfile.read(length).decode("utf-8") if length else "{}"
                try:
                    payload = json.loads(raw_body)
                except json.JSONDecodeError:
                    self.send_error(400, "Invalid JSON")
                    return
                faculty_id = str(payload.get("faculty_id", ""))
                status = str(payload.get("status", "AVAILABLE")).upper()
                if not faculty_id:
                    self.send_error(400, "faculty_id is required")
                    return
                status = "BUSY" if status == "BUSY" else "AVAILABLE"
                if server.faculty_status_updater is not None:
                    server.faculty_status_updater(faculty_id, status)
                server.clear_faculty_request(faculty_id)
                self._send_json({"ok": True, "faculty_id": faculty_id, "status": status})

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


def build_faculty_payload(snapshot: dict[str, Any], request: dict[str, Any] | None, faculty_id: str) -> dict[str, Any]:
    faculty = snapshot.get("faculty", {})
    member = faculty.get(faculty_id, {})
    active_request = request if request and request.get("active") else None
    return {
        "faculty_id": faculty_id,
        "name": str(member.get("name", faculty_id or "Faculty")),
        "dept": str(member.get("dept", "General")),
        "room": str(member.get("room", "Unknown")),
        "status": str(member.get("status", "AVAILABLE")).upper(),
        "request": active_request,
        "server_time": time.time(),
    }


def render_faculty_page(faculty_id: str, faculty: dict[str, Any], base_url: str) -> str:
    name = html.escape(str(faculty.get("name", faculty_id or "Faculty")))
    dept = html.escape(str(faculty.get("dept", "General")))
    room = html.escape(str(faculty.get("room", "Unknown")))
    status = html.escape(str(faculty.get("status", "AVAILABLE")).upper())
    faculty_id_js = json.dumps(faculty_id)
    base_url_js = json.dumps(base_url)
    return f"""<!doctype html>
<html lang='en'>
<head>
<meta charset='utf-8'>
<meta name='viewport' content='width=device-width, initial-scale=1'>
<title>{name} faculty panel</title>
<style>
:root{{color-scheme:dark;}}
*{{box-sizing:border-box;}}
body{{margin:0;font-family:Arial,sans-serif;background:#0f1117;color:#edf5ff;}}
main{{min-height:100vh;padding:20px;display:flex;flex-direction:column;gap:16px;max-width:560px;margin:0 auto;}}
.top{{padding:22px 0 4px;}}
h1{{font-size:34px;line-height:1.05;margin:0 0 8px;}}
.muted{{color:#9fb0c9;}}
.panel{{background:#161b27;border:1px solid #2a3040;border-radius:18px;padding:18px;}}
.status{{display:inline-flex;align-items:center;gap:8px;padding:8px 12px;border-radius:999px;font-weight:700;background:#14301f;color:#73df86;}}
.status.busy{{background:#3a1515;color:#ff7777;}}
.dot{{width:10px;height:10px;border-radius:50%;background:currentColor;}}
.request{{border-color:#378add;background:#132338;box-shadow:0 0 0 1px rgba(55,138,221,.35);}}
.request h2{{font-size:28px;margin:0 0 10px;}}
.message{{font-size:20px;line-height:1.45;margin:12px 0;color:#dbe9fb;}}
.empty{{min-height:220px;display:flex;flex-direction:column;justify-content:center;align-items:flex-start;gap:10px;}}
.actions{{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:16px;}}
button{{border:0;border-radius:14px;padding:16px 12px;font-size:17px;font-weight:700;color:white;}}
.available{{background:#247a3a;}}
.busy{{background:#9f3030;}}
.ghost{{background:#223044;color:#d6e4f5;}}
.pulse{{animation:pulse 1s ease-in-out infinite alternate;}}
@keyframes pulse{{from{{transform:scale(1);}}to{{transform:scale(1.018);}}}}
</style>
</head>
<body>
<main>
  <section class='top'>
    <h1>{name}</h1>
    <div class='muted'>{dept} - Room {room}</div>
  </section>
  <section class='panel'>
    <span id='status' class='status'><span class='dot'></span><span>{status}</span></span>
    <p id='sync' class='muted'>Waiting for kiosk updates...</p>
  </section>
  <section id='requestCard' class='panel empty'>
    <h2>No active request</h2>
    <p class='muted'>Keep this page open during the demo. New kiosk requests will appear here.</p>
  </section>
</main>
<script>
const facultyId = {faculty_id_js};
const baseUrl = {base_url_js};
let lastRequestTs = 0;

function setStatus(status) {{
  const pill = document.getElementById('status');
  pill.classList.toggle('busy', status === 'BUSY');
  pill.querySelector('span:last-child').textContent = status;
}}

function notifyOnce(request) {{
  if (!request || request.ts === lastRequestTs) return;
  lastRequestTs = request.ts;
  if (navigator.vibrate) navigator.vibrate([180, 80, 180]);
  try {{
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.frequency.value = 880;
    gain.gain.value = 0.08;
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    setTimeout(() => {{ osc.stop(); ctx.close(); }}, 180);
  }} catch (err) {{}}
}}

async function setFacultyStatus(status) {{
  await fetch(`${{baseUrl}}/api/faculty/status`, {{
    method: 'POST',
    headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify({{faculty_id: facultyId, status}})
  }});
  await refresh();
}}

function render(data) {{
  setStatus(data.status || 'AVAILABLE');
  document.getElementById('sync').textContent = `Last sync ${{new Date().toLocaleTimeString()}}`;
  const card = document.getElementById('requestCard');
  if (data.request) {{
    notifyOnce(data.request);
    card.className = 'panel request pulse';
    card.innerHTML = `
      <h2>Meeting request</h2>
      <div class="message">${{data.request.student_msg || 'Student is requesting a meeting.'}}</div>
      <div class="muted">Received ${{new Date((data.request.ts || Date.now())).toLocaleTimeString()}}</div>
      <div class="actions">
        <button class="available" onclick="setFacultyStatus('AVAILABLE')">Available</button>
        <button class="busy" onclick="setFacultyStatus('BUSY')">Busy</button>
      </div>`;
  }} else {{
    card.className = 'panel empty';
    card.innerHTML = `
      <h2>No active request</h2>
      <p class="muted">Keep this page open during the demo. New kiosk requests will appear here.</p>
      <div class="actions">
        <button class="available" onclick="setFacultyStatus('AVAILABLE')">Mark available</button>
        <button class="busy" onclick="setFacultyStatus('BUSY')">Mark busy</button>
      </div>`;
  }}
}}

async function refresh() {{
  const res = await fetch(`${{baseUrl}}/api/faculty?faculty=${{encodeURIComponent(facultyId)}}`, {{cache: 'no-store'}});
  render(await res.json());
}}

refresh();
setInterval(refresh, 1000);
</script>
</body>
</html>"""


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
