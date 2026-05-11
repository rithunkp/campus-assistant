
"""Presentation-ready Pygame kiosk UI for the smart campus demo."""
from __future__ import annotations

import queue, threading, time
from dataclasses import dataclass
from typing import Any, Optional

try:
    import cv2
except ImportError:
    cv2 = None
try:
    import numpy as np
except ImportError:
    np = None
import pygame
import pyttsx3
try:
    import qrcode
except ImportError:
    qrcode = None

from kiosk.gesture_engine import FIST, OPEN_PALM, PINCH_SELECT, GestureResult, PointerResult

HOME="HOME"; MAP="MAP"; ROOMS="ROOMS"; FACULTY="FACULTY"; STATUS="STATUS"; HELP="HELP"; MEETING_SENT="MEETING_SENT"
FPS=30; LOGICAL_WIDTH=1920; LOGICAL_HEIGHT=1080; CW=900; CH=600; RW=72; RH=62; CORR_X1=195; CORR_X2=705; CORR_Y1=222; CORR_Y2=358
KIOSK_POINT={"x":CW/2,"y":CH/2}

@dataclass(slots=True)
class Button:
    label: str
    rect: pygame.Rect
    action: str
    payload: str = ""

class KioskUI:
    """Pygame front end that renders campus state and reacts to pointer gestures."""
    def __init__(self, room_layout:list[dict[str,Any]], faculty_layout:list[dict[str,Any]], accessibility_enabled:bool=False, width:int=0, height:int=0, route_base_url:str="http://127.0.0.1:8080", simulator_enabled:bool=False, fullscreen:bool=False) -> None:
        pygame.init(); pygame.font.init()
        self.width=LOGICAL_WIDTH; self.height=LOGICAL_HEIGHT
        self.window_width,self.window_height=self._choose_window_size(width,height,fullscreen)
        self.window=pygame.display.set_mode((self.window_width,self.window_height), pygame.FULLSCREEN if fullscreen else pygame.RESIZABLE)
        self.screen=pygame.Surface((self.width,self.height)).convert()
        self._display_rect=pygame.Rect(0,0,self.window_width,self.window_height)
        pygame.display.set_caption("Smart Campus Gesture Kiosk")
        self.clock=pygame.time.Clock(); self.running=False; self.current_page=HOME
        self.accessibility_enabled=accessibility_enabled; self.route_base_url=route_base_url.rstrip("/")
        self.simulator_enabled=simulator_enabled; self.mqtt_connected=False; self.last_classroom_update=0.0; self.last_faculty_ack=0.0; self.status_message="Ready for demo"
        self.gesture_queue:queue.Queue[GestureResult]=queue.Queue(); self.pointer_queue:queue.Queue[PointerResult]=queue.Queue(); self.state_queue:queue.Queue[dict[str,Any]]=queue.Queue(); self.action_queue:queue.Queue[dict[str,Any]]=queue.Queue()
        self._webcam_lock=threading.Lock(); self._webcam_frame:Optional[np.ndarray]=None
        self.pointer=PointerResult(0.5,0.5,False,False,False,time.time()); self.cursor=pygame.Vector2(self.width/2,self.height/2)
        self.buttons:list[Button]=[]; self.room_hitboxes:dict[str,pygame.Rect]={}; self.faculty_hitboxes:dict[str,pygame.Rect]={}
        self.selected_room_id:Optional[str]=None; self.selected_faculty_id:Optional[str]=str(faculty_layout[0]["faculty_id"]) if faculty_layout else None
        self.current_floor="ground"; self.room_scroll=0; self.faculty_scroll=0; self._meeting_sent_deadline=0.0; self._qr_cache:dict[str,pygame.Surface]={}
        self._last_nav_gesture=""; self._last_nav_time=0.0; self._last_pinch_action=0.0
        self._state_snapshot={"rooms":{str(r["room_id"]):self._build_room_snapshot(r) for r in room_layout},"faculty":{str(f["faculty_id"]):self._build_faculty_snapshot(f) for f in faculty_layout}}
        self._room_order=sorted([str(r["room_id"]) for r in room_layout], key=lambda rid:(self._state_snapshot["rooms"][rid].get("floor","ground"),self._state_snapshot["rooms"][rid].get("wing","north"),int(self._state_snapshot["rooms"][rid].get("index",0))))
        self._faculty_order=[str(f["faculty_id"]) for f in faculty_layout]
        self.font_xs=pygame.font.SysFont("segoeui",18); self.font_small=pygame.font.SysFont("segoeui",24); self.font_body=pygame.font.SysFont("segoeui",32); self.font_heading=pygame.font.SysFont("segoeui",54,bold=True); self.font_logo=pygame.font.SysFont("segoeui",76,bold=True)
        self.tts_engine=pyttsx3.init(); self._tts_queue:queue.Queue[str]=queue.Queue(); threading.Thread(target=self._tts_worker,daemon=True).start()

    def run(self, stop_event:threading.Event)->None:
        self.running=True; self._announce("Smart Campus kiosk ready. Move your finger to control the cursor. Pinch and release to select.")
        while self.running and not stop_event.is_set():
            self._process_pygame_events(stop_event); self._process_external_queues(); self._update_timers(); self._render(); self._present(); pygame.display.flip(); self.clock.tick(FPS)
        self.running=False; pygame.quit()
    def update_webcam_frame(self, frame_bgr:Optional[np.ndarray])->None:
        if frame_bgr is not None:
            with self._webcam_lock: self._webcam_frame=frame_bgr.copy()
    def push_state_snapshot(self, snapshot:dict[str,Any])->None: self.state_queue.put(snapshot)
    def push_gesture(self, result:GestureResult)->None: self.gesture_queue.put(result)
    def push_pointer(self, pointer:PointerResult)->None: self.pointer_queue.put(pointer)
    def update_hardware_status(self, mqtt_connected:Optional[bool]=None, last_classroom_update:Optional[float]=None, last_faculty_ack:Optional[float]=None, simulator_enabled:Optional[bool]=None, message:Optional[str]=None)->None:
        if mqtt_connected is not None: self.mqtt_connected=mqtt_connected
        if last_classroom_update is not None: self.last_classroom_update=last_classroom_update
        if last_faculty_ack is not None: self.last_faculty_ack=last_faculty_ack
        if simulator_enabled is not None: self.simulator_enabled=simulator_enabled
        if message is not None: self.status_message=message

    def _process_pygame_events(self, stop_event:threading.Event)->None:
        for event in pygame.event.get():
            if event.type==pygame.QUIT: stop_event.set(); self.running=False
            elif event.type==pygame.VIDEORESIZE: self._resize_window(event.w,event.h)
            elif event.type==pygame.KEYDOWN: self._handle_key(event.key, stop_event)
            elif event.type==pygame.MOUSEMOTION: self.cursor.update(self._window_to_kiosk(event.pos))
            elif event.type==pygame.MOUSEBUTTONDOWN and event.button==1: self._activate_at(self._window_to_kiosk(event.pos))
            elif event.type==pygame.MOUSEWHEEL:
                if self.current_page==ROOMS: self.room_scroll=max(0,self.room_scroll-event.y*80)
                if self.current_page==FACULTY: self.faculty_scroll=max(0,self.faculty_scroll-event.y*80)
    def _handle_key(self,key:int,stop_event:threading.Event)->None:
        if key in (pygame.K_ESCAPE,pygame.K_q): stop_event.set(); self.running=False
        elif key==pygame.K_h: self._set_page(HOME)
        elif key==pygame.K_m: self._set_page(MAP)
        elif key==pygame.K_r: self._set_page(ROOMS)
        elif key==pygame.K_f: self._set_page(FACULTY)
        elif key==pygame.K_s: self._set_page(STATUS)
        elif key==pygame.K_TAB and self.current_page==MAP: self.current_floor="first" if self.current_floor=="ground" else "ground"
        elif key==pygame.K_SPACE: self._activate_at(self.cursor)
    def _process_external_queues(self)->None:
        while True:
            try: self._state_snapshot=self.state_queue.get_nowait()
            except queue.Empty: break
        while True:
            try:
                self.pointer=self.pointer_queue.get_nowait()
                if self.pointer.present:
                    target=pygame.Vector2(self.pointer.x*self.width,self.pointer.y*self.height)
                    if self.cursor.distance_to(target)>8: self.cursor=self.cursor.lerp(target,0.32)
                if self.pointer.just_pinched: self._pinch_activate()
            except queue.Empty: break
        while True:
            try:
                g=self.gesture_queue.get_nowait()
                self._handle_gesture(g)
            except queue.Empty: break
    def _update_timers(self)->None:
        if self.current_page==MEETING_SENT and time.time()>=self._meeting_sent_deadline: self._set_page(FACULTY)
    def _activate_at(self,pos:pygame.Vector2)->None:
        for b in self.buttons:
            if b.rect.collidepoint(pos.x,pos.y): self._handle_action(b.action,b.payload); return
        if self.current_page==MAP:
            for rid,rect in self.room_hitboxes.items():
                if rect.collidepoint(pos.x,pos.y): self.selected_room_id=rid; return
        if self.current_page==FACULTY:
            for fid,rect in self.faculty_hitboxes.items():
                if rect.collidepoint(pos.x,pos.y): self.selected_faculty_id=fid; return
    def _handle_action(self,action:str,payload:str="")->None:
        if action=="page": self._set_page(payload)
        elif action=="floor": self.current_floor=payload
        elif action=="room":
            self.selected_room_id=payload; room=self._state_snapshot["rooms"].get(payload,{})
            self.current_floor=str(room.get("floor",self.current_floor)); self._set_page(MAP)
        elif action=="qr" and self.selected_room_id: self._set_page(HELP)
        elif action=="faculty_request": self._send_request_for_selected_faculty()
        elif action=="toggle_simulator": self.action_queue.put({"type":"toggle_simulator"})
    def _send_request_for_selected_faculty(self)->None:
        if not self.selected_faculty_id: return
        f=self._state_snapshot["faculty"].get(self.selected_faculty_id,{})
        self.action_queue.put({"type":"faculty_request","faculty_id":self.selected_faculty_id,"student_msg":f"Meeting request at kiosk for {f.get('name',self.selected_faculty_id)}","ts":int(time.time()*1000)})
        self._meeting_sent_deadline=time.time()+2.5; self._set_page(MEETING_SENT)
    def _set_page(self,page:str)->None:
        if page and self.current_page!=page: self.current_page=page; self._announce(f"{page.title()} screen")
    def _pinch_activate(self)->None:
        now=time.time()
        if now-self._last_pinch_action<0.65: return
        self._last_pinch_action=now; self._activate_at(self.cursor)
    def _handle_gesture(self,g:GestureResult)->None:
        now=time.time()
        if g.gesture_name==PINCH_SELECT:
            self._pinch_activate(); return
        nav_targets={OPEN_PALM:HOME, FIST:STATUS}
        if g.gesture_name not in nav_targets:
            return
        if g.gesture_name==self._last_nav_gesture and now-self._last_nav_time<1.75:
            return
        self._last_nav_gesture=g.gesture_name; self._last_nav_time=now; self._set_page(nav_targets[g.gesture_name])
    def _next_page(self,step:int)->None:
        pages=[HOME,MAP,ROOMS,FACULTY,STATUS,HELP]
        if self.current_page not in pages: self._set_page(HOME); return
        self._set_page(pages[(pages.index(self.current_page)+step)%len(pages)])
    def _scroll_current(self,delta:int)->None:
        if self.current_page==ROOMS: self.room_scroll=max(0,self.room_scroll+delta)
        elif self.current_page==FACULTY: self.faculty_scroll=max(0,self.faculty_scroll+delta)
        elif self.current_page==MAP: self.current_floor="first" if delta>0 else "ground"

    def _choose_window_size(self,width:int,height:int,fullscreen:bool)->tuple[int,int]:
        info=pygame.display.Info(); display_w=max(640,info.current_w or LOGICAL_WIDTH); display_h=max(360,info.current_h or LOGICAL_HEIGHT)
        if fullscreen: return display_w,display_h
        if width>0 and height>0: return min(width,display_w),min(height,display_h)
        max_w=int(display_w*0.92); max_h=int(display_h*0.86); scale=min(max_w/LOGICAL_WIDTH,max_h/LOGICAL_HEIGHT,1.0)
        return max(960,int(LOGICAL_WIDTH*scale)),max(540,int(LOGICAL_HEIGHT*scale))
    def _resize_window(self,width:int,height:int)->None:
        self.window_width=max(640,width); self.window_height=max(360,height); self.window=pygame.display.set_mode((self.window_width,self.window_height),pygame.RESIZABLE); self._update_display_rect()
    def _update_display_rect(self)->None:
        scale=min(self.window_width/self.width,self.window_height/self.height)
        w=max(1,int(self.width*scale)); h=max(1,int(self.height*scale))
        self._display_rect=pygame.Rect((self.window_width-w)//2,(self.window_height-h)//2,w,h)
    def _window_to_kiosk(self,pos:tuple[int,int])->pygame.Vector2:
        if not self._display_rect.width or not self._display_rect.height: return pygame.Vector2(self.width/2,self.height/2)
        x=(pos[0]-self._display_rect.x)*self.width/self._display_rect.width; y=(pos[1]-self._display_rect.y)*self.height/self._display_rect.height
        return pygame.Vector2(max(0,min(self.width,x)),max(0,min(self.height,y)))
    def _present(self)->None:
        self._update_display_rect(); self.window.fill((0,0,0))
        scaled=pygame.transform.smoothscale(self.screen,self._display_rect.size)
        self.window.blit(scaled,self._display_rect.topleft)

    def _render(self)->None:
        self.buttons=[]; self.room_hitboxes={}; self.faculty_hitboxes={}; self.screen.fill((15,17,23)); self._draw_shell()
        if self.current_page==HOME: self._draw_home()
        elif self.current_page==MAP: self._draw_map()
        elif self.current_page==ROOMS: self._draw_rooms()
        elif self.current_page==FACULTY: self._draw_faculty()
        elif self.current_page==STATUS: self._draw_status_page()
        elif self.current_page==HELP: self._draw_qr_page()
        elif self.current_page==MEETING_SENT: self._draw_meeting_sent()
        self._draw_webcam_thumbnail(); self._draw_cursor()
    def _draw_shell(self)->None:
        pygame.draw.rect(self.screen,(22,27,39),pygame.Rect(0,0,self.width,104)); self._text("CampusAssist",self.font_heading,(38,24),(230,240,255))
        x=680
        for page,label in [(HOME,"Home"),(MAP,"Map"),(ROOMS,"Rooms"),(FACULTY,"Faculty"),(STATUS,"Status")]:
            self._button(label,pygame.Rect(x,28,132,48),"page",page,self.current_page==page); x+=144
        self._status_chip(self.width-220,35,"MQTT",self.mqtt_connected); self._status_chip(self.width-108,35,"SIM",self.simulator_enabled)
    def _draw_home(self)->None:
        self._text("Gesture-controlled campus guidance",self.font_logo,(70,170),(245,248,255)); self._text("Index finger moves cursor. Pinch and release to select. Hold open palm for Home or fist for Status.",self.font_body,(78,268),(142,162,190))
        cards=[("Find a room","Open the two-floor map, pick a classroom, and hand off route to phone.",MAP),("Classroom availability","See all rooms with live occupancy or simulator fallback data.",ROOMS),("Call faculty","Notify the faculty ESP32 LED and buzzer panel.",FACULTY),("Demo health","Check MQTT, ESP32 updates, phone URL, and simulator mode.",STATUS)]
        for i,(title,body,page) in enumerate(cards):
            rect=pygame.Rect(78+(i%2)*690,390+(i//2)*230,630,180); self._panel(rect); self._text(title,self.font_heading,(rect.x+28,rect.y+24),(230,240,255)); self._wrap(body,self.font_small,pygame.Rect(rect.x+30,rect.y+94,rect.width-60,70),(142,162,190)); self.buttons.append(Button(title,rect,"page",page))
        self._draw_selected_room_panel(pygame.Rect(1460,165,390,610))
    def _draw_map(self)->None:
        map_rect=pygame.Rect(54,142,1220,812); self._panel(map_rect); self._button("Ground",pygame.Rect(86,164,130,44),"floor","ground",self.current_floor=="ground"); self._button("First",pygame.Rect(230,164,130,44),"floor","first",self.current_floor=="first")
        self._draw_college_map(pygame.Rect(86,230,1130,690)); self._draw_selected_room_panel(pygame.Rect(1300,142,560,812))
    def _draw_college_map(self,canvas:pygame.Rect)->None:
        sx=canvas.width/CW; sy=canvas.height/CH
        tx=lambda x:int(canvas.x+x*sx); ty=lambda y:int(canvas.y+y*sy)
        tr=lambda x,y,w,h:pygame.Rect(tx(x),ty(y),max(2,int(w*sx)),max(2,int(h*sy)))
        pygame.draw.rect(self.screen,(15,17,23),canvas,border_radius=12)
        for gx in range(0,CW,44): pygame.draw.line(self.screen,(22,28,40),(tx(gx),canvas.y),(tx(gx),canvas.bottom))
        for gy in range(0,CH,44): pygame.draw.line(self.screen,(22,28,40),(canvas.x,ty(gy)),(canvas.right,ty(gy)))
        pygame.draw.rect(self.screen,(26,42,66),tr(CORR_X1,CORR_Y1,CORR_X2-CORR_X1,CORR_Y2-CORR_Y1),border_radius=6); pygame.draw.rect(self.screen,(55,138,221),tr(CORR_X1,CORR_Y1,CORR_X2-CORR_X1,CORR_Y2-CORR_Y1),2,border_radius=6)
        self._text("CORRIDOR",self.font_xs,(tx(CW/2)-44,ty(CH/2)-10),(75,112,158)); pygame.draw.circle(self.screen,(226,75,75),(tx(KIOSK_POINT["x"]),ty(KIOSK_POINT["y"])),18); self._text("YOU",self.font_xs,(tx(KIOSK_POINT["x"])-17,ty(KIOSK_POINT["y"])-9),(255,255,255))
        for rid in self._rooms_for_floor(self.current_floor):
            room=self._state_snapshot["rooms"].get(rid,{}); rc=self._room_rect(room); rect=tr(rc["x"],rc["y"],rc["w"],rc["h"]); avail=bool(room.get("available",True)); selected=rid==self.selected_room_id
            pygame.draw.rect(self.screen,(42,34,0) if selected else ((13,43,20) if avail else (43,13,13)),rect,border_radius=8); pygame.draw.rect(self.screen,(255,214,0) if selected else ((77,170,77) if avail else (204,68,68)),rect,3 if selected else 2,border_radius=8)
            self._text(rid,self.font_xs,(rect.centerx-18,rect.y+14),(220,232,245)); self._text(f"{room.get('occupancy_count',0)}/{room.get('capacity',30)}",self.font_xs,(rect.centerx-20,rect.y+38),(104,211,109) if avail else (255,119,119)); self.room_hitboxes[rid]=rect
        if self.selected_room_id in self._rooms_for_floor(self.current_floor): self._draw_route(canvas,sx,sy)
    def _draw_route(self,canvas:pygame.Rect,sx:float,sy:float)->None:
        routes=self._routes_for_room(self.selected_room_id or "")
        for i,r in enumerate(routes[:2]):
            pts=[(int(canvas.x+p["x"]*sx),int(canvas.y+p["y"]*sy)) for p in r["pts"]]
            if len(pts)>1: pygame.draw.lines(self.screen,(239,159,39) if i else (55,138,221),False,pts,3 if i else 6)
        if routes: end=routes[0]["pts"][-1]; pygame.draw.circle(self.screen,(55,138,221),(int(canvas.x+end["x"]*sx),int(canvas.y+end["y"]*sy)),10)
    def _draw_selected_room_panel(self,rect:pygame.Rect)->None:
        self._panel(rect); self._text("Selected destination",self.font_body,(rect.x+28,rect.y+24),(230,240,255))
        if not self.selected_room_id:
            self._wrap("Pinch a room on the map or choose one from Rooms to generate a route and phone QR.",self.font_small,pygame.Rect(rect.x+28,rect.y+92,rect.width-56,160),(142,162,190)); return
        room=self._state_snapshot["rooms"].get(self.selected_room_id,{}); avail=bool(room.get("available",True)); self._text(str(room.get("name",self.selected_room_id)),self.font_heading,(rect.x+28,rect.y+92),(245,248,255))
        y=rect.y+174
        for row in [f"Floor: {str(room.get('floor','ground')).title()}",f"Wing: {str(room.get('wing','north')).title()}",f"Occupancy: {room.get('occupancy_count',0)} / {room.get('capacity',30)}",f"Status: {'Available' if avail else 'Occupied'}"]:
            self._text(row,self.font_small,(rect.x+32,y),(142,162,190)); y+=42
        routes=self._routes_for_room(self.selected_room_id)
        if routes: self._wrap(f"Optimal route: {routes[0]['label']} ({routes[0]['dist']} units).",self.font_small,pygame.Rect(rect.x+28,y+20,rect.width-56,100),(220,232,245))
        self._button("Show QR for phone",pygame.Rect(rect.x+32,rect.bottom-96,rect.width-64,56),"qr",self.selected_room_id,True)
    def _draw_rooms(self)->None:
        self._text("Classroom availability",self.font_heading,(72,150),(245,248,255)); viewport=pygame.Rect(72,230,1280,720); self._panel(viewport); x0,y0=viewport.x+28,viewport.y+28-self.room_scroll; card_w,card_h,gap=282,142,24; max_y=0
        for i,rid in enumerate(self._room_order):
            room=self._state_snapshot["rooms"].get(rid,{}); rect=pygame.Rect(x0+(i%4)*(card_w+gap),y0+(i//4)*(card_h+gap),card_w,card_h); max_y=max(max_y,rect.bottom)
            if rect.bottom<viewport.y or rect.y>viewport.bottom: continue
            avail=bool(room.get("available",True)); self._card(rect,(24,34,48),(77,170,77) if avail else (204,68,68)); self._text(rid,self.font_body,(rect.x+18,rect.y+18),(245,248,255)); self._text(str(room.get("name",rid)),self.font_xs,(rect.x+20,rect.y+60),(142,162,190)); self._text(f"{room.get('occupancy_count',0)} / {room.get('capacity',30)}",self.font_small,(rect.x+20,rect.y+95),(104,211,109) if avail else (255,119,119)); self.buttons.append(Button(rid,rect,"room",rid))
        self.room_scroll=min(self.room_scroll,max(0,max_y-viewport.bottom+60)); self._draw_selected_room_panel(pygame.Rect(1390,230,470,720))
    def _draw_faculty(self)->None:
        self._text("Faculty notification panel",self.font_heading,(72,150),(245,248,255)); viewport=pygame.Rect(72,230,1100,650); self._panel(viewport); y=viewport.y+26-self.faculty_scroll
        for fid in self._faculty_order:
            f=self._state_snapshot["faculty"].get(fid,{}); rect=pygame.Rect(viewport.x+28,y,viewport.width-56,112); y+=132
            if rect.bottom<viewport.y or rect.y>viewport.bottom: continue
            selected=fid==self.selected_faculty_id; busy=f.get("status")=="BUSY"; self._card(rect,(29,43,62) if selected else (24,34,48),(204,68,68) if busy else (77,170,77)); self._text(str(f.get("name",fid)),self.font_body,(rect.x+24,rect.y+18),(245,248,255)); self._text(f"{f.get('dept','General')} | Room {f.get('room','Unknown')}",self.font_small,(rect.x+26,rect.y+62),(142,162,190)); self._text(str(f.get("status","AVAILABLE")),self.font_small,(rect.right-170,rect.y+38),(255,119,119) if busy else (104,211,109)); self.faculty_hitboxes[fid]=rect
        self._panel(pygame.Rect(1220,230,640,650)); selected=self._state_snapshot["faculty"].get(self.selected_faculty_id or "",{}); self._text("Meeting request",self.font_body,(1252,264),(245,248,255))
        if selected: self._wrap(f"Pinch Send Request to notify {selected.get('name')} on the faculty ESP32 LED and buzzer panel.",self.font_small,pygame.Rect(1252,330,560,150),(142,162,190)); self._button("Send Request",pygame.Rect(1252,520,540,66),"faculty_request",active=True)
        self._wrap("Backup: click a faculty row with mouse, or use the gesture cursor and pinch.",self.font_small,pygame.Rect(1252,660,540,140),(120,140,168))
    def _draw_status_page(self)->None:
        self._text("Demo hardware status",self.font_heading,(72,150),(245,248,255)); cards=[("MQTT broker","Connected" if self.mqtt_connected else "Offline / simulator fallback",self.mqtt_connected),("Classroom ESP32",self._age_text(self.last_classroom_update), time.time()-self.last_classroom_update<15 if self.last_classroom_update else False),("Faculty ESP32",self._age_text(self.last_faculty_ack), time.time()-self.last_faculty_ack<30 if self.last_faculty_ack else False),("Simulator","Enabled" if self.simulator_enabled else "Disabled",self.simulator_enabled)]
        for i,(title,body,ok) in enumerate(cards):
            rect=pygame.Rect(76+(i%2)*650,250+(i//2)*210,590,160); self._card(rect,(24,34,48),(77,170,77) if ok else (239,159,39)); self._text(title,self.font_body,(rect.x+26,rect.y+24),(245,248,255)); self._text(body,self.font_small,(rect.x+28,rect.y+88),(142,162,190))
        self._panel(pygame.Rect(76,710,1240,190)); self._wrap(f"Phone route server: {self.route_base_url}. Join the phone to the same Wi-Fi or laptop hotspot, select a room, then scan QR.",self.font_small,pygame.Rect(108,746,1120,80),(220,232,245)); self._wrap(self.status_message,self.font_small,pygame.Rect(108,828,1120,50),(142,162,190)); self._button("Toggle simulator",pygame.Rect(1390,280,430,70),"toggle_simulator",active=self.simulator_enabled); self._button("Open map",pygame.Rect(1390,380,430,70),"page",MAP,active=True)
    def _draw_qr_page(self)->None:
        self._text("Phone handoff QR",self.font_heading,(72,150),(245,248,255)); self._panel(pygame.Rect(96,250,760,620))
        if self.selected_room_id: self._draw_qr(self.selected_room_id,pygame.Rect(220,325,420,420)); self._wrap(self._route_url(self.selected_room_id),self.font_small,pygame.Rect(136,775,680,70),(142,162,190))
        self._panel(pygame.Rect(920,250,860,620)); self._wrap("Scan this QR on a phone connected to the same Wi-Fi/hotspot. The phone opens the selected route page and can be carried from the kiosk.",self.font_body,pygame.Rect(970,310,760,180),(230,240,255)); self._wrap("If the QR does not open, type the shown URL into the phone browser and confirm both devices are on the same network.",self.font_small,pygame.Rect(970,560,760,120),(142,162,190)); self._button("Back to map",pygame.Rect(970,730,320,64),"page",MAP,active=True)
    def _draw_meeting_sent(self)->None:
        rect=pygame.Rect(450,260,1020,520); self._panel(rect); pygame.draw.circle(self.screen,(77,170,77),(self.width//2,420),62); pygame.draw.lines(self.screen,(255,255,255),False,[(910,420),(948,458),(1018,374)],10); self._text("Meeting Request Sent",self.font_heading,(650,540),(245,248,255)); self._text("Faculty ESP32 should buzz for 1 second and keep LED on for 5 seconds.",self.font_small,(575,620),(142,162,190))
    def _draw_webcam_thumbnail(self)->None:
        with self._webcam_lock: frame=None if self._webcam_frame is None else self._webcam_frame.copy()
        rect=pygame.Rect(self.width-260,self.height-190,220,150); pygame.draw.rect(self.screen,(18,25,36),rect,border_radius=12)
        if frame is None: self._text("Camera",self.font_small,(rect.x+64,rect.y+58),(90,110,136)); return
        if cv2 is None: self._text("OpenCV",self.font_small,(rect.x+58,rect.y+58),(239,159,39)); return
        thumb=cv2.cvtColor(cv2.resize(frame,(200,130)),cv2.COLOR_BGR2RGB); surface=pygame.image.frombuffer(thumb.tobytes(),thumb.shape[1::-1],"RGB"); self.screen.blit(surface,(rect.x+10,rect.y+10))
    def _draw_cursor(self)->None:
        color=(0,255,230) if self.pointer.pinching else (255,214,0); pygame.draw.circle(self.screen,color,(int(self.cursor.x),int(self.cursor.y)),14,3); pygame.draw.circle(self.screen,color,(int(self.cursor.x),int(self.cursor.y)),3)
        if not self.pointer.present: self._text("No hand detected - mouse backup active",self.font_xs,(self.width-520,self.height-32),(239,159,39))
    def _draw_qr(self,room_id:str,rect:pygame.Rect)->None:
        surface=self._qr_surface(room_id,rect.size)
        if surface is not None: self.screen.blit(surface,rect.topleft)
        else: self._wrap(self._route_url(room_id),self.font_xs,rect,(230,240,255))
    def _qr_surface(self,room_id:str,size:tuple[int,int])->Optional[pygame.Surface]:
        key=f"{room_id}:{size[0]}x{size[1]}:{self.route_base_url}"
        if key in self._qr_cache: return self._qr_cache[key]
        if qrcode is None: return None
        img=qrcode.make(self._route_url(room_id)).convert("RGB").resize(size); surface=pygame.image.fromstring(img.tobytes(),img.size,"RGB"); self._qr_cache[key]=surface; return surface
    def _route_url(self,room_id:str)->str: return f"{self.route_base_url}/route?room={room_id}"
    def _rooms_for_floor(self,floor:str)->list[str]: return [rid for rid in self._room_order if self._state_snapshot["rooms"].get(rid,{}).get("floor")==floor]
    def _room_rect(self,room:dict[str,Any])->dict[str,float]:
        wing=str(room.get("wing","north")); idx=int(room.get("index",0))
        if wing in ("north","south"):
            start_x=(CW-(5*(RW+6)-6))/2; return {"x":start_x+idx*(RW+6),"y":80 if wing=="north" else 460,"w":RW,"h":RH}
        start_y=(CH-(4*(RH+6)-6))/2; return {"x":60 if wing=="west" else 772-RW,"y":start_y+idx*(RH+6),"w":RW,"h":RH}
    def _routes_for_room(self,room_id:str)->list[dict[str,Any]]:
        room=self._state_snapshot["rooms"].get(room_id)
        if not room: return []
        rc=self._room_rect(room); wing=str(room.get("wing","north")); entry=self._corridor_entry(rc,wing); k=KIOSK_POINT
        room_entry={"x":rc["x"]+rc["w"]/2,"y":rc["y"]+rc["h"]/2}
        if wing=="north": room_entry={"x":rc["x"]+rc["w"]/2,"y":rc["y"]+rc["h"]}
        if wing=="south": room_entry={"x":rc["x"]+rc["w"]/2,"y":rc["y"]}
        if wing=="west": room_entry={"x":rc["x"]+rc["w"],"y":rc["y"]+rc["h"]/2}
        if wing=="east": room_entry={"x":rc["x"],"y":rc["y"]+rc["h"]/2}
        if wing=="north": raw=[([k,{"x":k["x"],"y":CORR_Y1},{"x":entry["x"],"y":CORR_Y1},room_entry],"Center to North corridor"),([k,{"x":CORR_X1,"y":k["y"]},{"x":CORR_X1,"y":CORR_Y1},{"x":entry["x"],"y":CORR_Y1},room_entry],"West corridor to North")]
        elif wing=="south": raw=[([k,{"x":k["x"],"y":CORR_Y2},{"x":entry["x"],"y":CORR_Y2},room_entry],"Center to South corridor"),([k,{"x":CORR_X2,"y":k["y"]},{"x":CORR_X2,"y":CORR_Y2},{"x":entry["x"],"y":CORR_Y2},room_entry],"East corridor to South")]
        elif wing=="west": raw=[([k,{"x":CORR_X1,"y":k["y"]},{"x":CORR_X1,"y":entry["y"]},room_entry],"Direct to West corridor"),([k,{"x":k["x"],"y":CORR_Y1},{"x":CORR_X1,"y":CORR_Y1},{"x":CORR_X1,"y":entry["y"]},room_entry],"North junction to West")]
        else: raw=[([k,{"x":CORR_X2,"y":k["y"]},{"x":CORR_X2,"y":entry["y"]},room_entry],"Direct to East corridor"),([k,{"x":k["x"],"y":CORR_Y2},{"x":CORR_X2,"y":CORR_Y2},{"x":CORR_X2,"y":entry["y"]},room_entry],"South junction to East")]
        routes=[]
        for pts,label in raw:
            dist=0
            for i in range(1,len(pts)): dist+=((pts[i]["x"]-pts[i-1]["x"])**2+(pts[i]["y"]-pts[i-1]["y"])**2)**0.5
            routes.append({"pts":pts,"label":label,"dist":round(dist)})
        return sorted(routes,key=lambda r:r["dist"])
    def _corridor_entry(self,rc:dict[str,float],wing:str)->dict[str,float]:
        if wing=="north": return {"x":rc["x"]+rc["w"]/2,"y":CORR_Y1}
        if wing=="south": return {"x":rc["x"]+rc["w"]/2,"y":CORR_Y2}
        if wing=="west": return {"x":CORR_X1,"y":rc["y"]+rc["h"]/2}
        return {"x":CORR_X2,"y":rc["y"]+rc["h"]/2}
    def _button(self,label:str,rect:pygame.Rect,action:str,payload:str="",active:bool=False)->None:
        pygame.draw.rect(self.screen,(24,95,165) if active else (18,25,36),rect,border_radius=10); pygame.draw.rect(self.screen,(55,138,221) if active else (42,48,64),rect,2,border_radius=10)
        txt=self.font_small.render(label,True,(255,255,255) if active else (142,162,190)); self.screen.blit(txt,(rect.centerx-txt.get_width()//2,rect.centery-txt.get_height()//2)); self.buttons.append(Button(label,rect,action,payload))
    def _panel(self,rect:pygame.Rect)->None: pygame.draw.rect(self.screen,(18,23,34),rect,border_radius=16); pygame.draw.rect(self.screen,(42,48,64),rect,1,border_radius=16)
    def _card(self,rect:pygame.Rect,fill:tuple[int,int,int],accent:tuple[int,int,int])->None: pygame.draw.rect(self.screen,fill,rect,border_radius=12); pygame.draw.rect(self.screen,accent,pygame.Rect(rect.x,rect.y,8,rect.height),border_radius=12); pygame.draw.rect(self.screen,(42,48,64),rect,1,border_radius=12)
    def _status_chip(self,x:int,y:int,label:str,ok:bool)->None: pygame.draw.circle(self.screen,(77,170,77) if ok else (239,159,39),(x,y+18),7); self._text(label,self.font_xs,(x+14,y+6),(180,198,220))
    def _text(self,text:str,font:pygame.font.Font,pos:tuple[int,int],color:tuple[int,int,int])->None: self.screen.blit(font.render(text,True,color),pos)
    def _wrap(self,text:str,font:pygame.font.Font,rect:pygame.Rect,color:tuple[int,int,int])->None:
        words=text.split(); line=""; y=rect.y
        for word in words:
            test=f"{line} {word}".strip()
            if font.size(test)[0]<=rect.width: line=test
            else:
                self._text(line,font,(rect.x,y),color); y+=font.get_height()+6; line=word
                if y>rect.bottom-font.get_height(): return
        if line and y<=rect.bottom-font.get_height(): self._text(line,font,(rect.x,y),color)
    def _age_text(self,ts:float)->str:
        if not ts: return "No update yet"
        return f"Last update {max(0,int(time.time()-ts))}s ago"
    def _announce(self,text:str)->None:
        if self.accessibility_enabled: self._tts_queue.put(text)
    def _tts_worker(self)->None:
        while True:
            text=self._tts_queue.get()
            try: self.tts_engine.say(text); self.tts_engine.runAndWait()
            except Exception: pass
    @staticmethod
    def _build_room_snapshot(room:dict[str,Any])->dict[str,Any]:
        occ=int(room.get("occupancy_count",0)); threshold=int(room.get("threshold",15))
        return {"occupancy_count":occ,"capacity":int(room.get("capacity",30)),"available":occ<threshold,"last_updated":float(room.get("last_updated",time.time())),"name":str(room.get("name",room["room_id"])),"x":int(room.get("x",0)),"y":int(room.get("y",0)),"width":int(room.get("width",80)),"height":int(room.get("height",60)),"floor":str(room.get("floor","ground")),"wing":str(room.get("wing","north")),"index":int(room.get("index",0)),"threshold":threshold}
    @staticmethod
    def _build_faculty_snapshot(member:dict[str,Any])->dict[str,Any]: return {"name":str(member.get("name",member["faculty_id"])),"dept":str(member.get("dept","General")),"room":str(member.get("room","Unknown")),"status":str(member.get("status","AVAILABLE")).upper()}
