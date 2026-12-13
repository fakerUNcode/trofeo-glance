"""On-demand Offscreen Headless Edge/Chrome CDP Web Widget Renderer."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import socket
import struct
import subprocess
import threading
import time
from typing import Any, Optional
from urllib.parse import urlparse
from urllib.request import urlopen

from PIL import Image

from .config import get_app_data_dir

log = logging.getLogger(__name__)

WEB_WIDGET_TEMPLATES: dict[str, dict[str, str]] = {
    "neon_clock": {
        "name": "赛博霓虹时钟",
        "html": """<!doctype html><html><head><meta charset="utf-8"><style>
html,body{margin:0;height:100%;overflow:hidden;background:radial-gradient(circle at 20% 20%,#1b2342,#0a0e1a 70%);color:#eef6ff;font-family:"Segoe UI",sans-serif;display:flex;align-items:center;justify-content:center;}
.wrap{text-align:center;width:100%;padding:14px;}
.time{font-size:clamp(34px,16vw,84px);font-weight:800;letter-spacing:2px;background:linear-gradient(90deg,#38bdf8,#a855f7,#f472b6);-webkit-background-clip:text;-webkit-text-fill-color:transparent;text-shadow:0 0 24px rgba(56,189,248,.28);}
.meta{margin-top:6px;font-size:14px;color:#94a3b8;display:flex;justify-content:center;gap:14px;}
.pill{padding:3px 10px;border-radius:999px;background:rgba(56,189,248,.12);border:1px solid rgba(56,189,248,.35);color:#7dd3fc;}
</style></head><body><div class="wrap"><div class="time" id="tm">--:--:--</div><div class="meta"><span class="pill" id="wx">Weather</span><span class="pill" id="cpu">CPU --%</span></div></div>
<script>
function tick(){const d=new Date();document.getElementById('tm').textContent=d.toTimeString().slice(0,8);
const s=window.TROFEO_STATE||{};if(s.weather&&s.weather.city){document.getElementById('wx').textContent=s.weather.city+' '+Math.round(s.weather.temp_c||0)+'°C';}
if(s.telemetry){document.getElementById('cpu').textContent='CPU '+Math.round(s.telemetry.cpu_pct||0)+'%';}}
setInterval(tick,250);tick();
</script></body></html>""",
    },
    "starfield_3d": {
        "name": "3D 音频响应星海",
        "html": """<!doctype html><html><head><meta charset="utf-8"><style>
html,body{margin:0;height:100%;overflow:hidden;background:#050811;}
canvas{width:100%;height:100%;display:block;}
.hud{position:fixed;bottom:10px;left:14px;font:600 12px "Segoe UI",sans-serif;color:rgba(203,213,225,.85);letter-spacing:.08em;}
</style></head><body><canvas id="c"></canvas><div class="hud" id="hud">WARP READY</div>
<script>
const c=document.getElementById('c'),x=c.getContext('2d');
let w=0,h=0;function rs(){w=c.width=innerWidth;h=c.height=innerHeight;}rs();onresize=rs;
const stars=Array.from({length:160},()=>({x:(Math.random()-.5)*2,y:(Math.random()-.5)*2,z:Math.random()}));
let lastTs=0;
function loop(ts){
  const dt=lastTs?Math.min(0.1,(ts-lastTs)/1000)*60:1;lastTs=ts;
  const s=window.TROFEO_STATE||{};const rms=(s.media&&s.media.rms)||0;const spd=(0.004+rms*0.025)*dt;
  x.fillStyle='rgba(5,8,17,0.34)';x.fillRect(0,0,w,h);
  for(const st of stars){
    st.z-=spd;if(st.z<=0.02){st.x=(Math.random()-.5)*2;st.y=(Math.random()-.5)*2;st.z=1;}
    const px=w/2+(st.x/st.z)*w*0.5,py=h/2+(st.y/st.z)*h*0.5,sz=(1-st.z)*3.2;
    x.fillStyle=`rgba(147,197,253,${Math.min(1,1.1-st.z)})`;x.beginPath();x.arc(px,py,sz,0,6.28);x.fill();
  }
  const ag=(s.agents||[])[0];
  document.getElementById('hud').textContent=ag?(ag.display_name+' · '+ag.zh_label):'TROFEO STARFIELD';
  requestAnimationFrame(loop);
}requestAnimationFrame(loop);
</script></body></html>""",
    },
    "system_hud": {
        "name": "科幻遥测仪表板",
        "html": """<!doctype html><html><head><meta charset="utf-8"><style>
html,body{margin:0;height:100%;overflow:hidden;background:#0b1117;color:#e2e8f0;font-family:"Consolas","Segoe UI",monospace;padding:12px;box-sizing:border-box;}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;height:100%;}
.box{background:rgba(15,23,42,.88);border:1px solid #1e3a5f;border-radius:10px;padding:10px;display:flex;flex-direction:column;justify-content:space-between;}
.lbl{font-size:11px;color:#38bdf8;text-transform:uppercase;letter-spacing:.1em;}
.val{font-size:clamp(22px,6vw,40px);font-weight:700;color:#f8fafc;}
.sub{font-size:12px;color:#94a3b8;}
</style></head><body><div class="grid">
<div class="box"><div class="lbl">CPU</div><div class="val" id="cpu">--%</div><div class="sub" id="freq">-- GHz</div></div>
<div class="box"><div class="lbl">MEMORY</div><div class="val" id="mem">--%</div><div class="sub" id="mem_sub">-- GB</div></div>
<div class="box"><div class="lbl">AGENTS</div><div class="val" id="ag">0</div><div class="sub" id="ag_sub">IDLE</div></div>
</div><script>
setInterval(()=>{const s=window.TROFEO_STATE||{};const t=s.telemetry||{};
document.getElementById('cpu').textContent=Math.round(t.cpu_pct||0)+'%';
document.getElementById('freq').textContent=(t.cpu_freq_ghz||0)+' GHz';
document.getElementById('mem').textContent=Math.round(t.mem_pct||0)+'%';
document.getElementById('mem_sub').textContent=(t.mem_used_gb||0)+' / '+(t.mem_total_gb||0)+' G';
const ags=s.agents||[];document.getElementById('ag').textContent=ags.length;
document.getElementById('ag_sub').textContent=ags[0]?ags[0].task_title.slice(0,18):'Standby';},300);
</script></body></html>""",
    },
    "github_pulse": {
        "name": "极客代码脉冲卡",
        "html": """<!doctype html><html><head><meta charset="utf-8"><style>
html,body{margin:0;height:100%;overflow:hidden;background:#0d1117;color:#c9d1d9;font-family:"Segoe UI",sans-serif;padding:14px;box-sizing:border-box;display:flex;flex-direction:column;justify-content:space-between;}
.hdr{display:flex;justify-content:space-between;align-items:center;font-size:13px;font-weight:700;color:#58a6ff;}
.cells{display:grid;grid-template-columns:repeat(14,1fr);gap:4px;margin:8px 0;}
.cell{aspect-ratio:1;border-radius:3px;background:#161b22;}
.l1{background:#0e4429;}.l2{background:#006d32;}.l3{background:#26a641;}.l4{background:#39d353;}
.foot{font-size:12px;color:#8b949e;display:flex;justify-content:space-between;}
</style></head><body>
<div class="hdr"><span id="br">git: main</span><span id="tok">0 tok</span></div>
<div class="cells" id="cells"></div>
<div class="foot"><span id="st">Steps: 0</span><span id="ag">Trofeo Pulse</span></div>
<script>
const cells=document.getElementById('cells');
for(let i=0;i<42;i++){const d=document.createElement('div');d.className='cell';cells.appendChild(d);}
setInterval(()=>{const s=window.TROFEO_STATE||{};const t=s.telemetry||{};const ag=(s.agents||[])[0];
document.getElementById('br').textContent='git: '+(t.git_branch||'main')+(t.git_dirty?' *'+t.git_dirty:'');
if(ag&&ag.quota){document.getElementById('tok').textContent=((ag.quota.tokens_5h||0)/1e6).toFixed(2)+'M 5h';
document.getElementById('st').textContent='5h Steps: '+(ag.quota.steps_5h||0);
document.getElementById('ag').textContent=ag.display_name;}
const seed=((ag&&ag.step_count)||1)+(Math.floor(Date.now()/1500)%7);
[...cells.children].forEach((c,i)=>{const v=(i*7+seed)%11;c.className='cell'+(v>8?' l4':v>6?' l3':v>4?' l2':v>2?' l1':'');});
},500);
</script></body></html>""",
    },
}


class _SimpleWS:
    """Minimal pure-stdlib RFC 6455 WebSocket client for localhost Chrome DevTools Protocol."""

    def __init__(self, ws_url: str, timeout: float = 4.0) -> None:
        parsed = urlparse(ws_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket handshake closed")
            buf += chunk
        head = buf.split(b"\r\n\r\n", 1)[0].decode("latin1")
        if "101" not in head.splitlines()[0]:
            raise ConnectionError(f"WebSocket handshake failed: {head.splitlines()[0]}")
        self._extra = buf.split(b"\r\n\r\n", 1)[1]

    def close(self) -> None:
        try:
            self._sock.close()
        except Exception:
            pass

    def _read_exact(self, n: int) -> bytes:
        out = bytearray()
        if self._extra:
            take = min(n, len(self._extra))
            out.extend(self._extra[:take])
            self._extra = self._extra[take:]
        while len(out) < n:
            chunk = self._sock.recv(n - len(out))
            if not chunk:
                raise ConnectionError("WebSocket EOF")
            out.extend(chunk)
        return bytes(out)

    def send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        ln = len(payload)
        if ln < 126:
            header.append(0x80 | ln)
        elif ln < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", ln))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", ln))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def recv_text(self) -> str:
        fragments: list[bytes] = []
        while True:
            b1, b2 = self._read_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            has_mask = bool(b2 & 0x80)
            ln = b2 & 0x7F
            if ln == 126:
                ln = struct.unpack("!H", self._read_exact(2))[0]
            elif ln == 127:
                ln = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if has_mask else b""
            data = self._read_exact(ln)
            if has_mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x8:
                raise ConnectionError("WebSocket closed by server")
            if opcode == 0x9:
                # Pong
                continue
            if opcode == 0xA:
                continue
            fragments.append(data)
            if fin:
                return b"".join(fragments).decode("utf-8", errors="ignore")


def _find_browser_bin() -> Optional[str]:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class WebWidgetEngine:
    """Manages on-demand headless Edge/Chrome CDP capture for custom HTML/URL widgets."""

    def __init__(self, server_host: str = "127.0.0.1", server_port: int = 8765) -> None:
        self._server_host = server_host
        self._server_port = server_port
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._specs: dict[str, dict[str, Any]] = {}
        self._frames: dict[str, Image.Image] = {}
        self._last_state: dict[str, Any] = {}
        self._last_request_ts: float = 0.0

        self._proc: Optional[subprocess.Popen[Any]] = None
        self._cdp_port: int = 0
        self._pages: dict[str, dict[str, Any]] = {}
        self._msg_id: int = 1

    def set_server_addr(self, host: str, port: int) -> None:
        self._server_host = host
        self._server_port = port

    def start(self) -> None:
        self._stop.clear()
        if not self._thread or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run_loop, name="web-widget-cdp", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._shutdown_browser()

    def get_inline_spec(self, widget_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            sp = self._specs.get(widget_id)
            return dict(sp) if sp else None

    def get_frame(
        self,
        widget_id: str,
        spec: dict[str, Any],
        w: int,
        h: int,
        state_payload: dict[str, Any],
    ) -> Optional[Image.Image]:
        now = time.time()
        with self._lock:
            self._last_request_ts = now
            self._last_state = state_payload
            self._specs[widget_id] = {
                "widget_id": widget_id,
                "mode": str(spec.get("mode") or "template"),
                "template": str(spec.get("template") or "neon_clock"),
                "url": str(spec.get("url") or ""),
                "html": str(spec.get("html") or ""),
                "transparent_bg": bool(spec.get("transparent_bg", False)),
                "refresh_ms": max(33, min(10000, int(spec.get("refresh_ms") or 500))),
                "width": max(80, int(w)),
                "height": max(60, int(h)),
            }
            return self._frames.get(widget_id)

    def _shutdown_browser(self) -> None:
        with self._lock:
            for pinfo in list(self._pages.values()):
                ws = pinfo.get("ws")
                if ws:
                    ws.close()
            self._pages.clear()
            if self._proc is not None:
                try:
                    self._proc.terminate()
                    self._proc.wait(timeout=2)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
                self._proc = None
                self._cdp_port = 0

    def _ensure_browser(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        browser = _find_browser_bin()
        if not browser:
            return False
        port = _pick_free_port()
        prof = get_app_data_dir() / "web_widget_profile"
        prof.mkdir(parents=True, exist_ok=True)
        args = [
            browser,
            "--headless=new",
            "--disable-gpu-sandbox",
            "--no-first-run",
            "--no-default-browser-check",
            "--hide-scrollbars",
            "--mute-audio",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={prof}",
            "about:blank",
        ]
        try:
            self._proc = subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
            self._cdp_port = port
            for _ in range(25):
                if self._stop.is_set():
                    return False
                try:
                    with urlopen(f"http://127.0.0.1:{port}/json/version", timeout=0.4) as r:
                        if r.status == 200:
                            return True
                except Exception:
                    time.sleep(0.15)
        except Exception as exc:
            log.debug("Failed to start headless browser: %s", exc)
        self._shutdown_browser()
        return False

    def _cdp_call(self, ws: _SimpleWS, method: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        mid = self._msg_id
        self._msg_id += 1
        ws.send_text(json.dumps({"id": mid, "method": method, "params": params or {}}))
        deadline = time.time() + 4.0
        while time.time() < deadline:
            raw = ws.recv_text()
            msg = json.loads(raw)
            if msg.get("id") == mid:
                return msg.get("result") or {}
        return {}

    def _target_url(self, spec: dict[str, Any]) -> str:
        mode = spec["mode"]
        if mode == "url" and spec["url"].strip():
            return spec["url"].strip()
        return f"http://{self._server_host}:{self._server_port}/api/web-widget-page/{spec['widget_id']}"

    def _ensure_page(self, spec: dict[str, Any]) -> Optional[dict[str, Any]]:
        wid = spec["widget_id"]
        info = self._pages.get(wid)
        if info and info.get("ws"):
            return info

        try:
            with urlopen(f"http://127.0.0.1:{self._cdp_port}/json/new?about:blank", timeout=2.0) as r:
                target = json.loads(r.read().decode("utf-8"))
        except Exception:
            try:
                from urllib.request import Request

                req = Request(f"http://127.0.0.1:{self._cdp_port}/json/new?about:blank", method="PUT")
                with urlopen(req, timeout=2.0) as r:
                    target = json.loads(r.read().decode("utf-8"))
            except Exception:
                return None

        ws_url = target.get("webSocketDebuggerUrl")
        if not ws_url:
            return None
        ws = _SimpleWS(ws_url, timeout=4.0)
        self._cdp_call(ws, "Page.enable")
        self._cdp_call(ws, "Runtime.enable")
        info = {"ws": ws, "nav_sig": None, "size": (0, 0), "trans": None, "last_cap": 0.0}
        self._pages[wid] = info
        return info

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            now = time.time()
            with self._lock:
                specs = list(self._specs.values())
                last_req = self._last_request_ts
                state_snap = dict(self._last_state)

            if not specs or (now - last_req) > 30.0:
                if self._proc is not None:
                    self._shutdown_browser()
                self._stop.wait(0.5)
                continue

            if not self._ensure_browser():
                self._stop.wait(2.0)
                continue

            for sp in specs:
                if self._stop.is_set():
                    break
                wid = sp["widget_id"]
                try:
                    pinfo = self._ensure_page(sp)
                    if not pinfo:
                        continue
                    ws: _SimpleWS = pinfo["ws"]
                    sz = (sp["width"], sp["height"])
                    if pinfo["size"] != sz:
                        self._cdp_call(
                            ws,
                            "Emulation.setDeviceMetricsOverride",
                            {"width": sz[0], "height": sz[1], "deviceScaleFactor": 1, "mobile": False},
                        )
                        pinfo["size"] = sz

                    trans = sp["transparent_bg"]
                    if pinfo["trans"] != trans:
                        self._cdp_call(
                            ws,
                            "Emulation.setDefaultBackgroundColorOverride",
                            {"color": {"r": 0, "g": 0, "b": 0, "a": 0}} if trans else {},
                        )
                        pinfo["trans"] = trans

                    nav_sig = (sp["mode"], sp["template"], sp["url"], hash(sp["html"]))
                    if pinfo["nav_sig"] != nav_sig:
                        self._cdp_call(ws, "Page.navigate", {"url": self._target_url(sp)})
                        pinfo["nav_sig"] = nav_sig
                        time.sleep(0.25)

                    if (now - pinfo["last_cap"]) * 1000.0 < sp["refresh_ms"]:
                        continue

                    js_state = json.dumps(state_snap, ensure_ascii=False)
                    self._cdp_call(
                        ws,
                        "Runtime.evaluate",
                        {"expression": f"window.TROFEO_STATE = {js_state};"},
                    )
                    res = self._cdp_call(
                        ws,
                        "Page.captureScreenshot",
                        {"format": "png", "fromSurface": True},
                    )
                    b64 = res.get("data")
                    if b64:
                        raw_png = base64.b64decode(b64)
                        im = Image.open(io.BytesIO(raw_png)).convert("RGBA")
                        with self._lock:
                            self._frames[wid] = im
                        pinfo["last_cap"] = time.time()
                except Exception as exc:
                    log.debug("CDP capture error for %s: %s", wid, exc)
                    old = self._pages.pop(wid, None)
                    if old and old.get("ws"):
                        old["ws"].close()
            self._stop.wait(0.03)
