"""Trofeo Glance v2.2 Studio Web Server: 4-slot 2x2 Layout, Icon Picker, Agent/Board Toggles & Presets."""
from __future__ import annotations

import base64
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, unquote

from PIL import Image

from .agent_registry import AGENT_REGISTRY, resolve_agent_spec
from .collectors import AgentAggregator
from .collectors.custom_store import build_demo_agents
from .config import ConfigManager, LAYOUT_PRESETS
from .design_themes import get_design_theme, import_design_md_theme, list_all_themes
from .models import DisplaySnapshot, WeatherInfo
from .pet_engine import PetEngine
from .renderer.canvas import render_frame, render_widget_thumbnail
from .renderer.widget_icons import DEFAULT_WIDGET_ICONS, WIDGET_ICON_KEYS, render_widget_icon
from .widgets import WIDGET_CATALOG, get_widget_schema


class FrameBuffer:
    """Thread-safe holder for the latest rendered 1920x462 image + JPEG/PNG bytes."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._jpeg: bytes = b""
        self._png: Optional[bytes] = None
        self._image: Optional[Image.Image] = None
        self._snapshot: Optional[DisplaySnapshot] = None

    def update(self, img: Image.Image, jpeg_bytes: bytes, snap: DisplaySnapshot) -> None:
        with self._lock:
            self._image = img
            self._jpeg = jpeg_bytes
            self._png = None
            self._snapshot = snap

    def get_jpeg(self) -> bytes:
        with self._lock:
            return self._jpeg

    def get_png(self) -> bytes:
        with self._lock:
            if self._png is not None:
                return self._png
            if self._image is None:
                return b""
            out = io.BytesIO()
            self._image.save(out, format="PNG")
            self._png = out.getvalue()
            return self._png

    def get_snapshot_dict(self) -> dict[str, Any]:
        with self._lock:
            if self._snapshot is None:
                return {}
            return self._snapshot.to_dict()


def _autostart_target_cmd() -> str:
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable)
        daemon_exe = exe.parent / ("TrofeoGlanceDaemon" if sys.platform == "darwin" else "TrofeoGlanceDaemon.exe")
        if daemon_exe.exists():
            return str(daemon_exe) if sys.platform == "darwin" else f'"{daemon_exe}"'
        return str(exe) if sys.platform == "darwin" else f'"{exe}"'
    root = Path(__file__).resolve().parent.parent
    pyw = Path(sys.executable).with_name("pythonw.exe")
    py = pyw if (os.name == "nt" and pyw.exists()) else Path(sys.executable)
    return f'"{py}" "{root / "run_daemon.py"}"'


def _macos_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / "com.trofeoglance.daemon.plist"


def get_autostart_enabled() -> bool:
    if sys.platform == "darwin":
        return _macos_plist_path().exists()
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_READ,
        ) as k:
            val, _ = winreg.QueryValueEx(k, "TrofeoGlanceDaemon")
            return bool(val)
    except OSError:
        return False


def set_autostart_enabled(enabled: bool) -> bool:
    if sys.platform == "darwin":
        plist = _macos_plist_path()
        plist.parent.mkdir(parents=True, exist_ok=True)
        if enabled:
            cmd = _autostart_target_cmd()
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                '<plist version="1.0"><dict>\n'
                '<key>Label</key><string>com.trofeoglance.daemon</string>\n'
                f'<key>ProgramArguments</key><array><string>{cmd}</string></array>\n'
                '<key>RunAtLoad</key><true/>\n<key>KeepAlive</key><true/>\n'
                '</dict></plist>\n'
            )
            plist.write_text(xml, encoding="utf-8")
            subprocess.run(["launchctl", "load", str(plist)], check=False)
        else:
            if plist.exists():
                subprocess.run(["launchctl", "unload", str(plist)], check=False)
                plist.unlink(missing_ok=True)
        return get_autostart_enabled()

    if os.name != "nt":
        return False
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Run",
        0,
        winreg.KEY_SET_VALUE,
    ) as k:
        if enabled:
            winreg.SetValueEx(k, "TrofeoGlanceDaemon", 0, winreg.REG_SZ, _autostart_target_cmd())
        else:
            try:
                winreg.DeleteValue(k, "TrofeoGlanceDaemon")
            except OSError:
                pass
    return get_autostart_enabled()


_STUDIO_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Trofeo Glance Studio</title>
<style>
  :root { --bg:#e9eae6; --glass:rgba(255,255,255,0.74); --border:rgba(255,255,255,0.92); --line:#d8dce2; --ink:#1e2328; --muted:#5f666f; --accent:#1a73e8; --ok:#188038; --warn:#ea580c; }
  * { box-sizing:border-box; font-family:"Microsoft YaHei UI","PingFang SC","Segoe UI",sans-serif; }
  body { margin:0; background:radial-gradient(circle at 12% 10%, #dce4ed, transparent 45%), radial-gradient(circle at 88% 85%, #f3f1eb, transparent 50%), var(--bg); color:var(--ink); min-height:100vh; }
  .shell { max-width:1380px; margin:0 auto; padding:14px 20px 26px; }
  header { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:10px; margin-bottom:12px; }
  h1 { margin:0; font-size:18px; font-weight:700; letter-spacing:-0.01em; }
  .pill { display:inline-flex; align-items:center; gap:7px; padding:6px 13px; border-radius:999px; background:var(--glass); backdrop-filter:blur(14px); border:1px solid var(--border); font-size:12px; color:var(--muted); }
  .dot { width:8px; height:8px; border-radius:50%; background:var(--muted); }
  .dot.ok { background:var(--ok); } .dot.warn { background:var(--warn); }
  .glass-card { background:var(--glass); backdrop-filter:blur(16px); border:1px solid var(--border); border-radius:18px; padding:14px; box-shadow:0 8px 24px rgba(30,35,40,.06); margin-bottom:12px; }
  .preview-img { width:100%; height:auto; display:block; border-radius:12px; aspect-ratio:1920/462; object-fit:contain; background:#e4e5e0; }
  .tabs { display:flex; gap:8px; margin-bottom:12px; }
  .tab-btn { padding:8px 20px; border-radius:11px; border:1px solid var(--line); background:rgba(255,255,255,0.68); color:var(--muted); font-weight:600; font-size:13px; cursor:pointer; transition:.15s; }
  .tab-btn.active { background:var(--accent); color:#fff; border-color:var(--accent); }
  .panel { display:none; } .panel.active { display:block; }
  .grid2 { display:grid; grid-template-columns:repeat(auto-fit,minmax(300px,1fr)); gap:14px; }
  .subcard { background:rgba(255,255,255,0.66); border:1px solid var(--line); border-radius:14px; padding:14px; }
  label { display:block; font-size:12px; color:var(--muted); margin:8px 0 4px; }
  input, select, button { font-family:inherit; font-size:13px; border-radius:9px; border:1px solid var(--line); padding:7px 10px; background:#fff; color:var(--ink); }
  input[type=range] { padding:0; width:100%; accent-color:var(--accent); }
  .btn { cursor:pointer; font-weight:600; background:#f3f5f8; border:1px solid var(--line); transition:.15s; }
  .btn:hover { border-color:var(--accent); background:#e8f0fe; }
  .btn.primary { background:var(--accent); color:#fff; border-color:var(--accent); }
  .row { display:flex; gap:8px; align-items:center; flex-wrap:wrap; }

  /* Columns & 2x2 Sub-Grid */
  .cols-board { display:flex; gap:12px; overflow-x:auto; padding:4px 2px; min-height:185px; }
  .col-box { flex:1; min-width:220px; background:rgba(255,255,255,0.88); border:2px dashed #c8d0dc; border-radius:14px; padding:10px; cursor:grab; transition:.15s; }
  .col-box.drag-over { border-color:var(--accent); background:#e8f0fe; transform:scale(1.01); }
  .mods-wrap { display:flex; flex-direction:column; gap:6px; margin-top:8px; }
  .mods-wrap.grid2x2 { display:grid; grid-template-columns:1fr 1fr; gap:6px; }
  .mod-item { display:flex; justify-content:space-between; align-items:center; gap:5px; padding:7px 8px; background:#f2f5f9; border:1.5px solid #dfe5ee; border-radius:9px; font-size:12px; font-weight:600; cursor:pointer; }
  .mod-item.selected { border-color:var(--accent); background:#e8f0fe; }
  .mod-left { display:flex; align-items:center; gap:6px; min-width:0; }
  .mod-left img { width:16px; height:16px; flex-shrink:0; }
  .mod-left span { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }

  /* Inspector Drawer */
  .inspector { margin-top:10px; padding:12px 14px; border-radius:14px; background:rgba(255,255,255,0.85); border:1px solid var(--line); display:none; }
  .inspector.open { display:block; }
  .chip-toggle { padding:5px 12px; border-radius:999px; border:1px solid var(--line); background:#f5f7fa; color:var(--muted); font-size:12px; font-weight:600; cursor:pointer; }
  .chip-toggle.on { background:#e8f0fe; border-color:var(--accent); color:var(--accent); }
  .icon-picker { display:flex; flex-wrap:wrap; gap:6px; margin-top:8px; }
  .ic-btn { width:34px; height:34px; padding:5px; border-radius:9px; border:1.5px solid var(--line); background:#fff; cursor:pointer; display:flex; align-items:center; justify-content:center; }
  .ic-btn.active { border-color:var(--accent); background:#e8f0fe; }
  .ic-btn img { width:20px; height:20px; }

  /* Widget Visual Thumbnail Picker */
  .widget-lib { display:grid; grid-template-columns:repeat(auto-fill,minmax(172px,1fr)); gap:10px; margin-top:12px; }
  .w-tile { background:#fff; border:1px solid var(--line); border-radius:13px; padding:7px; cursor:grab; transition:.15s; display:flex; flex-direction:column; gap:5px; user-select:none; }
  .w-tile:hover { border-color:var(--accent); transform:translateY(-2px); box-shadow:0 6px 16px rgba(26,115,232,.14); }
  .w-tile img { width:100%; aspect-ratio:2/1; border-radius:8px; object-fit:cover; display:block; background:#eef1f5; pointer-events:none; }
  .w-tile span { font-size:12px; font-weight:700; text-align:center; color:var(--ink); }

  /* Themes */
  .themes-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(275px,1fr)); gap:12px; margin-top:12px; }
  .th-card { background:#fff; border:2px solid var(--line); border-radius:14px; padding:9px; cursor:pointer; transition:.15s; }
  .th-card.active { border-color:var(--accent); box-shadow:0 6px 18px rgba(26,115,232,.18); }
  .th-card img { width:100%; border-radius:8px; aspect-ratio:1920/462; object-fit:cover; display:block; background:#e9eae6; }
  .th-foot { display:flex; justify-content:space-between; align-items:center; margin-top:8px; }
  .th-title { font-weight:700; font-size:13px; }
  .swatches { display:flex; gap:4px; }
  .sw { width:12px; height:12px; border-radius:50%; border:1px solid rgba(0,0,0,.12); }

  .pet-card { display:inline-flex; flex-direction:column; align-items:center; gap:5px; padding:10px 14px; border-radius:13px; border:2px solid var(--line); background:#fff; cursor:pointer; }
  .pet-card.active { border-color:var(--accent); background:#eff6ff; }
</style>
</head>
<body>
<div class="shell">
  <header>
    <h1>Trofeo Glance</h1>
    <div class="row">
      <div class="pill"><span id="usbDot" class="dot"></span><span id="usbText">检测中</span></div>
      <button class="btn" onclick="stepCarousel(-1)">◀</button>
      <button class="btn" onclick="stepCarousel(1)">▶</button>
      <button class="btn" id="demoBtn" onclick="toggleDemo()">演示</button>
    </div>
  </header>

  <div class="glass-card">
    <img id="preview" class="preview-img" src="/frame.jpg" alt="Preview" />
  </div>

  <div class="tabs">
    <button class="tab-btn active" onclick="openTab('tabLayout', this)">布局</button>
    <button class="tab-btn" onclick="openTab('tabThemes', this)">主题</button>
    <button class="tab-btn" onclick="openTab('tabPets', this)">宠物</button>
    <button class="tab-btn" onclick="openTab('tabHardware', this)">设置</button>
  </div>

  <!-- Tab 1: Layout + Presets + 4-Slot 2x2 + Module Inspector -->
  <div id="tabLayout" class="panel active glass-card">
    <div class="row" style="justify-content:space-between;margin-bottom:8px;">
      <div class="row">
        <button class="btn" onclick="addColumn()">+ 分栏</button>
        <button class="btn" onclick="applyPreset('classic_3col')">经典三栏</button>
        <button class="btn" onclick="applyPreset('geek_2x2')">极客 2×2</button>
        <button class="btn" onclick="applyPreset('dual_board_2x2')">双屏看板</button>
        <button class="btn" onclick="applyPreset('focus_2col')">纯净双栏</button>
        <button class="btn primary" onclick="saveLayout()">应用</button>
      </div>
      <div class="row" style="font-size:12px;color:var(--muted);">
        <span>目标栏</span>
        <select id="targetColSel" style="width:auto;"></select>
      </div>
    </div>

    <div id="colsBoard" class="cols-board"></div>
    <div id="modInspector" class="inspector"></div>
    <div id="widgetLib" class="widget-lib"></div>
  </div>

  <!-- Tab 2: Themes -->
  <div id="tabThemes" class="panel glass-card">
    <div class="row" style="justify-content:flex-end;">
      <input id="mdSlug" placeholder="awesome-design-md slug" style="width:220px;" />
      <button class="btn primary" onclick="importDesignMd()">导入</button>
    </div>
    <div id="themesGrid" class="themes-grid"></div>
  </div>

  <!-- Tab 3: Pets -->
  <div id="tabPets" class="panel glass-card">
    <div class="grid2">
      <div class="subcard">
        <div class="row" style="justify-content:space-between;margin-bottom:10px;">
          <b>桌面宠物</b>
          <button id="petEnableBtn" class="chip-toggle on" onclick="togglePetEnabled()">✓ 已开启显示</button>
        </div>
        <div id="petsList" class="row"></div>
        <div class="row" style="margin-top:6px;">
          <div style="flex:1">
            <label>嵌入位置</label>
            <select id="petPos" onchange="savePetCfg()">
              <option value="agent_br">智能体区</option>
              <option value="board_br">Board 区</option>
              <option value="clock_br">时钟区</option>
              <option value="dedicated">仅独立模块</option>
              <option value="col:0">第 1 栏</option>
              <option value="col:1">第 2 栏</option>
              <option value="col:2">第 3 栏</option>
              <option value="col:3">第 4 栏</option>
            </select>
          </div>
          <div style="flex:1">
            <label>停靠锚点</label>
            <select id="petAnchor" onchange="savePetCfg()">
              <option value="br">右下</option>
              <option value="bl">左下</option>
              <option value="tr">右上</option>
              <option value="tl">左上</option>
              <option value="center">居中</option>
            </select>
          </div>
        </div>
        <label>缩放 <span id="petScaleLbl">1.0x</span></label>
        <input id="petScale" type="range" min="0.5" max="1.6" step="0.1" value="1.0" oninput="document.getElementById('petScaleLbl').textContent=this.value+'x'" onchange="savePetCfg()" />
      </div>
      <div class="subcard">
        <label>PetDex URL</label>
        <div class="row">
          <input id="petUrl" placeholder="https://petdex.dev/zh/pets/..." style="flex:1;" />
          <button class="btn primary" onclick="importPetUrl()">导入</button>
        </div>
        <label>本地 .zip / .webp / .gif / .png</label>
        <div class="row">
          <input id="petFile" type="file" accept=".zip,.webp,.gif,.png" style="flex:1;" />
          <button class="btn primary" onclick="uploadPetFile()">上传</button>
        </div>
        <div id="petMsg" style="font-size:12px;color:var(--ok);margin-top:8px;"></div>
      </div>
    </div>
  </div>

  <!-- Tab 4: Settings -->
  <div id="tabHardware" class="panel glass-card">
    <div class="grid2">
      <div class="subcard">
        <label>亮度 <span id="briLbl">100%</span></label>
        <input id="brightness" type="range" min="15" max="100" step="5" value="100" oninput="document.getElementById('briLbl').textContent=this.value+'%'" onchange="saveHwCfg()" />
        <label>磨砂 <span id="blurLbl">12px</span></label>
        <input id="frost_blur" type="range" min="0" max="24" step="2" value="12" oninput="document.getElementById('blurLbl').textContent=this.value+'px'" onchange="saveHwCfg()" />
        <label>透明度 <span id="opacLbl">74%</span></label>
        <input id="frost_opacity" type="range" min="40" max="95" step="2" value="74" oninput="document.getElementById('opacLbl').textContent=this.value+'%'" onchange="saveHwCfg()" />
        <div class="row" style="margin-top:6px;">
          <div style="flex:1">
            <label>方向</label>
            <select id="rotation" onchange="saveHwCfg()">
              <option value="auto">自动</option>
              <option value="0">0°</option><option value="180">180°</option>
              <option value="90">90°</option><option value="270">270°</option>
            </select>
          </div>
          <div style="flex:1">
            <label>轮播 (s)</label>
            <input id="carousel_interval_s" type="number" min="3" max="120" value="10" onchange="saveHwCfg()" />
          </div>
        </div>
        <label>天气城市 (空=GPS)</label>
        <div class="row">
          <input id="weather_city" placeholder="GPS 自动" style="flex:1;" />
          <button class="btn primary" onclick="saveHwCfg()">保存</button>
        </div>
        <div class="row" style="margin-top:12px;justify-content:space-between;">
          <span style="font-size:12px;font-weight:600;">开机静默自启</span>
          <button id="autoStartBtn" class="btn primary" onclick="toggleAutostart()">...</button>
        </div>
      </div>

      <div class="subcard">
        <label>HTTP Image</label>
        <input id="bridgeUrl" readonly onclick="this.select()" style="width:100%;" />
        <label>推送项目</label>
        <div class="row">
          <select id="pProv" style="flex:1;"></select>
          <select id="pStatus" style="flex:1;">
            <option value="working">on it.</option>
            <option value="needs_approval">your turn.</option>
            <option value="needs_input">over to you.</option>
            <option value="error">check.</option>
            <option value="done">all set.</option>
          </select>
        </div>
        <input id="pProj" value="payment-service" style="margin-top:8px;width:100%;" />
        <input id="pPrompt" value="正在执行接口测试…" style="margin-top:8px;width:100%;" />
        <div class="row" style="margin-top:10px;">
          <button class="btn primary" onclick="pushTestAgent()">推送</button>
          <a class="btn" href="/api/export-config" download="trofeo_config.json" style="text-decoration:none;padding:7px 12px;border-radius:9px;">导出配置</a>
        </div>
      </div>
    </div>
  </div>
</div>

<script>
document.getElementById('bridgeUrl').value = location.origin + '/frame.jpg';
let curCfg = {};
let curLayout = [];
let widgetCatalog = [];
let widgetIcons = [];
let themesLoaded = false;
let dragPayload = null;
let selLoc = {colIdx: 1, modIdx: 0};

function openTab(id, btn) {
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
  document.getElementById(id).classList.add('active');
  btn.classList.add('active');
  if (id === 'tabThemes' && !themesLoaded) { themesLoaded = true; loadThemes(); }
}

async function loadState() {
  try {
    const r = await fetch('/api/state');
    const s = await r.json();
    document.getElementById('usbDot').className = 'dot ' + (s.usb_connected ? 'ok' : 'warn');
    document.getElementById('usbText').textContent = s.usb_connected ? '已连接' : '预览';
    if (s.config && !curCfg.theme) {
      curCfg = s.config;
      curLayout = JSON.parse(JSON.stringify(curCfg.layout || []));
      syncFormFromCfg();
      renderColsBoard();
      renderWidgetLib();
      renderInspector();
    }
    document.getElementById('demoBtn').textContent = s.demo_mode ? '实况' : '演示';
  } catch (e) {}
}

function syncFormFromCfg() {
  document.getElementById('brightness').value = curCfg.brightness ?? 100;
  document.getElementById('briLbl').textContent = (curCfg.brightness ?? 100) + '%';
  document.getElementById('frost_blur').value = curCfg.frost_blur ?? 12;
  document.getElementById('blurLbl').textContent = (curCfg.frost_blur ?? 12) + 'px';
  const op = Math.round((curCfg.frost_opacity ?? 0.74) * 100);
  document.getElementById('frost_opacity').value = op;
  document.getElementById('opacLbl').textContent = op + '%';
  document.getElementById('rotation').value = curCfg.rotation || 'auto';
  document.getElementById('carousel_interval_s').value = curCfg.carousel_interval_s || 10;
  document.getElementById('weather_city').value = curCfg.weather_city || '';
  document.getElementById('petPos').value = curCfg.pet_position || 'agent_br';
  document.getElementById('petAnchor').value = curCfg.pet_anchor || 'br';
  document.getElementById('petScale').value = curCfg.pet_scale || 1.0;
  document.getElementById('petScaleLbl').textContent = (curCfg.pet_scale || 1.0) + 'x';
  const pe = curCfg.pet_enabled !== false;
  const pb = document.getElementById('petEnableBtn');
  if (pb) {
    pb.className = 'chip-toggle ' + (pe ? 'on' : '');
    pb.textContent = pe ? '✓ 已开启显示' : '已隐藏 (点击开启)';
  }
}

async function loadWidgetsAndIcons() {
  const [wr, ir] = await Promise.all([fetch('/api/widgets'), fetch('/api/widget-icons')]);
  widgetCatalog = (await wr.json()).widgets || [];
  widgetIcons = (await ir.json()).icons || [];
  renderWidgetLib();
  renderColsBoard();
  renderInspector();
}

function renderWidgetLib() {
  const lib = document.getElementById('widgetLib');
  if (!lib || !widgetCatalog.length) return;
  const th = encodeURIComponent(curCfg.theme || 'cement_frost');
  lib.innerHTML = '';
  widgetCatalog.forEach(w => {
    const tile = document.createElement('div');
    tile.className = 'w-tile';
    tile.draggable = true;
    tile.ondragstart = (e) => {
      dragPayload = {kind: 'new_widget', type: w.widget_type, title: w.name};
      e.dataTransfer.effectAllowed = 'copy';
      e.dataTransfer.setData('text/plain', w.widget_type);
    };
    tile.onclick = () => addWidgetToCol(Number(document.getElementById('targetColSel').value || 0), w.widget_type, w.name);
    tile.innerHTML = `<img src="/api/widget-preview/${encodeURIComponent(w.widget_type)}.jpg?theme=${th}" loading="lazy" alt="${w.name}" /><span>${w.name}</span>`;
    lib.appendChild(tile);
  });
}

function renderColsBoard() {
  const board = document.getElementById('colsBoard');
  const sel = document.getElementById('targetColSel');
  const prevSel = sel.value || '0';
  board.innerHTML = '';
  sel.innerHTML = '';

  curLayout.forEach((col, ci) => {
    const opt = document.createElement('option');
    opt.value = String(ci);
    opt.textContent = `#${ci + 1}`;
    sel.appendChild(opt);

    const box = document.createElement('div');
    box.className = 'col-box';
    box.draggable = true;
    box.ondragstart = (e) => {
      if (!dragPayload) dragPayload = {kind: 'col', colIdx: ci};
      e.dataTransfer.setData('text/plain', 'col:' + ci);
    };
    box.ondragend = () => { dragPayload = null; };
    box.ondragover = (e) => { e.preventDefault(); box.classList.add('drag-over'); };
    box.ondragleave = () => box.classList.remove('drag-over');
    box.ondrop = (e) => {
      e.preventDefault();
      box.classList.remove('drag-over');
      if (!dragPayload) return;
      if (dragPayload.kind === 'new_widget') {
        addWidgetToCol(ci, dragPayload.type, dragPayload.title);
      } else if (dragPayload.kind === 'col' && dragPayload.colIdx !== ci) {
        const moved = curLayout.splice(dragPayload.colIdx, 1)[0];
        curLayout.splice(ci, 0, moved);
        renderColsBoard();
        saveLayout();
      } else if (dragPayload.kind === 'mod') {
        const srcCol = curLayout[dragPayload.colIdx];
        const m = srcCol.modules.splice(dragPayload.modIdx, 1)[0];
        if ((col.modules || []).length >= 4) col.modules.shift();
        col.modules.push(m);
        selLoc = {colIdx: ci, modIdx: col.modules.length - 1};
        renderColsBoard();
        renderInspector();
        saveLayout();
      }
      dragPayload = null;
    };

    const wPct = Math.round((col.weight || 0.25) * 100);
    const hdr = document.createElement('div');
    hdr.innerHTML = `
      <div class="row" style="justify-content:space-between;">
        <b>#${ci + 1} · ${wPct}%</b>
        <button class="btn" style="padding:2px 8px;font-size:11px;" onclick="removeCol(${ci})">✕</button>
      </div>
      <input type="range" min="12" max="70" value="${wPct}" style="margin-top:6px;" oninput="curLayout[${ci}].weight=this.value/100;this.previousElementSibling.firstElementChild.textContent='#${ci+1} · '+this.value+'%'" onchange="saveLayout()" />
    `;
    box.appendChild(hdr);

    const mods = col.modules || [];
    const wrap = document.createElement('div');
    wrap.className = 'mods-wrap' + (mods.length >= 4 ? ' grid2x2' : '');
    mods.forEach((m, mi) => {
      const meta = widgetCatalog.find(w => w.widget_type === m.type);
      const isSel = selLoc.colIdx === ci && selLoc.modIdx === mi;
      const item = document.createElement('div');
      item.className = 'mod-item' + (isSel ? ' selected' : '');
      item.draggable = true;
      item.ondragstart = (e) => {
        e.stopPropagation();
        dragPayload = {kind: 'mod', colIdx: ci, modIdx: mi};
        e.dataTransfer.setData('text/plain', m.type);
      };
      item.ondragend = () => { dragPayload = null; };
      item.onclick = (e) => {
        if (e.target.tagName === 'BUTTON') return;
        selLoc = {colIdx: ci, modIdx: mi};
        renderColsBoard();
        renderInspector();
      };
      const icKey = m.icon || 'sparkle';
      const icHtml = icKey !== 'none' ? `<img src="/api/widget-icon/${encodeURIComponent(icKey)}.png" />` : '';
      item.innerHTML = `<div class="mod-left">${icHtml}<span>${m.label || (meta ? meta.name : m.type)}</span></div>
        <span><button class="btn" style="padding:1px 5px;" onclick="removeMod(${ci},${mi})">✕</button></span>`;
      wrap.appendChild(item);
    });
    box.appendChild(wrap);
    board.appendChild(box);
  });
  if (Number(prevSel) < curLayout.length) sel.value = prevSel;
}

function renderInspector() {
  const ins = document.getElementById('modInspector');
  const col = curLayout[selLoc.colIdx];
  const mod = col && col.modules ? col.modules[selLoc.modIdx] : null;
  if (!mod) { ins.className = 'inspector'; ins.innerHTML = ''; return; }
  ins.className = 'inspector open';

  if (mod.type === 'agent_stage') {
    const ad = curCfg.agent_display || {};
    const toggles = [
      ['show_brand_icon', '品牌图标'], ['show_agent_name', '智能体名'], ['show_project_name', '项目名'],
      ['show_chat_title', '对话任务'], ['show_status_phrase', '状态短语'], ['show_status_badge', '状态胶囊'],
      ['show_prompt', '动作摘要'], ['show_recent_steps', '最近进度'], ['show_elapsed', '时长'], ['show_step', 'Step'],
    ];
    ins.innerHTML = `
      <div class="row" style="justify-content:space-between;margin-bottom:8px;">
        <b>智能体显示控制</b>
        <div class="row">
          <select onchange="patchAgentDisplay({primary_header:this.value})" style="padding:4px 8px;">
            <option value="project" ${ad.primary_header==='project'?'selected':''}>项目名优先</option>
            <option value="chat" ${ad.primary_header==='chat'?'selected':''}>对话名优先</option>
            <option value="agent" ${ad.primary_header==='agent'?'selected':''}>智能体名优先</option>
          </select>
          <select onchange="patchAgentDisplay({layout_mode:this.value})" style="padding:4px 8px;">
            <option value="auto" ${ad.layout_mode==='auto'?'selected':''}>自动分屏</option>
            <option value="single" ${ad.layout_mode==='single'?'selected':''}>单卡特写</option>
            <option value="split_2" ${ad.layout_mode==='split_2'?'selected':''}>1:1 分屏</option>
          </select>
        </div>
      </div>
      <div class="row">${toggles.map(([k, lbl]) => `<button class="chip-toggle ${ad[k]!==false?'on':''}" onclick="toggleAgentKey('${k}')">${lbl}</button>`).join('')}</div>
    `;
    return;
  }

  if (mod.type === 'agent_board') {
    const bd = curCfg.board_display || {};
    const toggles = [
      ['show_agent_badge', '智能体标'], ['show_project', '项目名'], ['show_model', '当前模型'],
      ['show_step', '工作 Step'], ['show_quota_5h', '5小时'], ['show_quota_7d', '本周7天'], ['show_reset_time', '重置时间'],
    ];
    ins.innerHTML = `
      <div style="margin-bottom:8px;"><b>Board 显示控制</b></div>
      <div class="row">${toggles.map(([k, lbl]) => `<button class="chip-toggle ${bd[k]!==false?'on':''}" onclick="toggleBoardKey('${k}')">${lbl}</button>`).join('')}</div>
    `;
    return;
  }

  // Schema-Driven Per-Widget Inspector (every widget renders its own real toggles, styles, fields & icon!)
  const meta = widgetCatalog.find(w => w.widget_type === mod.type) || {};
  const schema = meta.schema || {supports_icon: true, styles: [], toggles: [], fields: []};
  const opts = mod.opts || {};
  const curStyle = mod.style || ((schema.styles && schema.styles[0]) ? schema.styles[0][0] : 'standard');
  const curIcon = mod.icon || meta.default_icon || 'sparkle';

  const stylesHtml = (schema.styles && schema.styles.length) ? `
    <div class="row">
      <b>样式</b>
      ${schema.styles.map(([sk, sl]) => `<button class="chip-toggle ${curStyle===sk?'on':''}" onclick="updateSelectedMod({style:'${sk}'})">${sl}</button>`).join('')}
    </div>
  ` : '<b>' + (meta.name || mod.type) + '</b>';

  const togglesHtml = (schema.toggles && schema.toggles.length) ? `
    <div class="row" style="margin-top:8px;">
      ${schema.toggles.map(([tk, tl, tdef]) => {
        const isOn = (opts[tk] !== undefined) ? Boolean(opts[tk]) : Boolean(tdef);
        return `<button class="chip-toggle ${isOn?'on':''}" onclick="toggleModOpt('${tk}', ${Boolean(tdef)})">${tl}</button>`;
      }).join('')}
    </div>
  ` : '';

  const fieldsHtml = (schema.fields && schema.fields.length) ? schema.fields.map(([fk, fl, ftype, fdef, fextra]) => {
    const curVal = (opts[fk] !== undefined) ? opts[fk] : (mod[fk] !== undefined ? mod[fk] : fdef);
    if (ftype === 'select') {
      return `<div class="row" style="gap:4px;"><span style="font-size:12px;color:var(--muted);">${fl}</span><select onchange="updateModOpt('${fk}', this.value)" style="padding:4px 8px;width:auto;">${(fextra||[]).map(([ov, ol]) => `<option value="${ov}" ${String(curVal)===String(ov)?'selected':''}>${ol}</option>`).join('')}</select></div>`;
    }
    const minAttr = (fextra && fextra.min !== undefined) ? `min="${fextra.min}" max="${fextra.max}"` : '';
    return `<div class="row" style="gap:4px;"><span style="font-size:12px;color:var(--muted);">${fl}</span><input type="${ftype}" ${minAttr} value="${curVal ?? ''}" placeholder="${fdef ?? ''}" style="width:92px;padding:4px 7px;" onchange="updateModOpt('${fk}', this.value)" /></div>`;
  }).join('') : '';

  const petBarHtml = (mod.type === 'pet_companion') ? `
    <div class="row" style="gap:6px;">
      <button class="chip-toggle ${curCfg.pet_enabled!==false?'on':''}" onclick="togglePetEnabled()">${curCfg.pet_enabled!==false?'✓ 显示宠物':'已隐藏'}</button>
    </div>
  ` : '';

  const titleInputHtml = schema.supports_icon ? `<input value="${mod.label || ''}" placeholder="自定义标题" style="width:110px;padding:4px 8px;" onchange="updateSelectedMod({label:this.value.trim()})" />` : '';

  const iconPickerHtml = schema.supports_icon ? `
    <div class="icon-picker">
      ${widgetIcons.map(k => `<button class="ic-btn ${curIcon===k?'active':''}" title="${k}" onclick="updateSelectedMod({icon:'${k}'})">${k==='none'?'<span style="font-size:11px;">无</span>':`<img src="/api/widget-icon/${encodeURIComponent(k)}.png" />`}</button>`).join('')}
    </div>
  ` : '';

  ins.innerHTML = `
    <div class="row" style="justify-content:space-between;">
      ${stylesHtml}
      <div class="row">${petBarHtml}${fieldsHtml}${titleInputHtml}</div>
    </div>
    ${togglesHtml}
    ${iconPickerHtml}
  `;
}

async function toggleModOpt(key, defVal) {
  const col = curLayout[selLoc.colIdx];
  const mod = col && col.modules ? col.modules[selLoc.modIdx] : null;
  if (!mod) return;
  if (!mod.opts) mod.opts = {};
  const cur = (mod.opts[key] !== undefined) ? Boolean(mod.opts[key]) : Boolean(defVal);
  mod.opts[key] = !cur;
  renderInspector();
  await saveLayout();
}
async function updateModOpt(key, val) {
  const col = curLayout[selLoc.colIdx];
  const mod = col && col.modules ? col.modules[selLoc.modIdx] : null;
  if (!mod) return;
  if (!mod.opts) mod.opts = {};
  mod.opts[key] = val;
  await saveLayout();
}
}

async function patchAgentDisplay(patch) {
  await patchConfig({agent_display: patch});
  renderInspector();
}
async function toggleAgentKey(k) {
  const cur = (curCfg.agent_display || {})[k] !== false;
  await patchAgentDisplay({[k]: !cur});
}
async function patchBoardDisplay(patch) {
  await patchConfig({board_display: patch});
  renderInspector();
}
async function toggleBoardKey(k) {
  const cur = (curCfg.board_display || {})[k] !== false;
  await patchBoardDisplay({[k]: !cur});
}
async function updateSelectedMod(patch) {
  const col = curLayout[selLoc.colIdx];
  const mod = col && col.modules ? col.modules[selLoc.modIdx] : null;
  if (!mod) return;
  Object.assign(mod, patch);
  renderColsBoard();
  renderInspector();
  await saveLayout();
}

function addColumn() {
  if (curLayout.length >= 4) return;
  curLayout.push({id: 'col_' + Date.now(), weight: 0.25, modules: [{type: 'cpu_monitor', icon: 'chip', style: 'ring'}]});
  selLoc = {colIdx: curLayout.length - 1, modIdx: 0};
  renderColsBoard(); renderInspector(); saveLayout();
}
function removeCol(ci) {
  if (curLayout.length <= 1) return;
  curLayout.splice(ci, 1);
  selLoc = {colIdx: 0, modIdx: 0};
  renderColsBoard(); renderInspector(); saveLayout();
}
function addWidgetToCol(ci, wtype, title) {
  const col = curLayout[ci];
  if (!col) return;
  if ((col.modules || []).length >= 4) col.modules.shift();
  col.modules.push({type: wtype, style: 'bar'});
  selLoc = {colIdx: ci, modIdx: col.modules.length - 1};
  renderColsBoard(); renderInspector(); saveLayout();
}
function removeMod(ci, mi) {
  curLayout[ci].modules.splice(mi, 1);
  selLoc = {colIdx: ci, modIdx: Math.max(0, mi - 1)};
  renderColsBoard(); renderInspector(); saveLayout();
}
async function applyPreset(pid) {
  const r = await fetch('/api/preset/' + encodeURIComponent(pid), {method: 'POST'});
  const d = await r.json();
  if (d.config) {
    curCfg = d.config;
    curLayout = JSON.parse(JSON.stringify(curCfg.layout));
    selLoc = {colIdx: 0, modIdx: 0};
    renderColsBoard(); renderInspector();
  }
}
async function saveLayout() { await patchConfig({layout: curLayout}); }

async function loadThemes() {
  const r = await fetch('/api/themes');
  const d = await r.json();
  const grid = document.getElementById('themesGrid');
  grid.innerHTML = '';
  (d.themes || []).forEach(t => {
    const card = document.createElement('div');
    card.className = 'th-card' + (curCfg.theme === t.theme_id ? ' active' : '');
    card.innerHTML = `
      <img src="/api/theme-preview/${encodeURIComponent(t.theme_id)}.jpg" loading="lazy" alt="${t.name}" />
      <div class="th-foot">
        <span class="th-title">${t.name}</span>
        <span class="swatches">
          <span class="sw" style="background:${t.bg}"></span>
          <span class="sw" style="background:${t.card}"></span>
          <span class="sw" style="background:${t.accent_primary}"></span>
          <span class="sw" style="background:${t.ink_primary}"></span>
        </span>
      </div>`;
    card.onclick = async () => {
      await patchConfig({theme: t.theme_id});
      document.querySelectorAll('.th-card').forEach(c => c.classList.remove('active'));
      card.classList.add('active');
      renderWidgetLib();
    };
    grid.appendChild(card);
  });
}

async function importDesignMd() {
  const slug = document.getElementById('mdSlug').value.trim();
  if (!slug) return;
  const r = await fetch('/api/themes/import', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({slug})});
  const d = await r.json();
  if (d.ok) { await patchConfig({theme: d.theme.theme_id}); loadThemes(); renderWidgetLib(); }
}

async function loadPets() {
  const r = await fetch('/api/pets');
  const d = await r.json();
  const list = document.getElementById('petsList');
  list.innerHTML = '';
  (d.pets || []).forEach(p => {
    const c = document.createElement('div');
    c.className = 'pet-card' + ((curCfg.pet_id || 'default_futaba') === p.pet_id ? ' active' : '');
    c.innerHTML = `<img src="${p.preview_url}" style="height:60px;width:auto;" /><b style="font-size:12px;">${p.display_name}</b>`;
    c.onclick = async () => { await patchConfig({pet_id: p.pet_id}); loadPets(); };
    list.appendChild(c);
  });
}
async function togglePetEnabled() {
  const nextVal = !(curCfg.pet_enabled !== false);
  const pos = (nextVal && curCfg.pet_position === 'hidden') ? 'agent_br' : curCfg.pet_position;
  await patchConfig({pet_enabled: nextVal, pet_position: pos});
  syncFormFromCfg();
  renderInspector();
}
async function savePetCfg() {
  await patchConfig({
    pet_enabled: true,
    pet_position: document.getElementById('petPos').value,
    pet_anchor: document.getElementById('petAnchor').value,
    pet_scale: Number(document.getElementById('petScale').value),
  });
  syncFormFromCfg();
}
async function importPetUrl() {
  const u = document.getElementById('petUrl').value.trim();
  if (!u) return;
  const r = await fetch('/api/pets/import', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({url:u})});
  const d = await r.json();
  if (d.ok) { document.getElementById('petMsg').textContent = d.pet.display_name; await patchConfig({pet_id:d.pet.pet_id}); loadPets(); }
  else document.getElementById('petMsg').textContent = d.error || 'ERR';
}
async function uploadPetFile() {
  const inp = document.getElementById('petFile');
  if (!inp.files.length) return;
  const f = inp.files[0];
  const reader = new FileReader();
  reader.onload = async () => {
    const b64 = reader.result.split(',')[1];
    const r = await fetch('/api/pets/import', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({filename:f.name, data_b64:b64})});
    const d = await r.json();
    if (d.ok) { document.getElementById('petMsg').textContent = d.pet.display_name; await patchConfig({pet_id:d.pet.pet_id}); loadPets(); }
    else document.getElementById('petMsg').textContent = d.error || 'ERR';
  };
  reader.readAsDataURL(f);
}

async function saveHwCfg() {
  await patchConfig({
    brightness: Number(document.getElementById('brightness').value),
    frost_blur: Number(document.getElementById('frost_blur').value),
    frost_opacity: Number(document.getElementById('frost_opacity').value) / 100.0,
    rotation: document.getElementById('rotation').value,
    carousel_interval_s: Number(document.getElementById('carousel_interval_s').value),
    weather_city: document.getElementById('weather_city').value.trim(),
  });
}

async function patchConfig(patch) {
  const r = await fetch('/api/config', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(patch)});
  const d = await r.json();
  if (d.config) curCfg = d.config;
}

async function refreshAutostart() {
  const r = await fetch('/api/autostart');
  const d = await r.json();
  document.getElementById('autoStartBtn').textContent = d.enabled ? '✓ 已开启' : '开启';
}
async function toggleAutostart() {
  const r = await fetch('/api/autostart');
  const d = await r.json();
  await fetch('/api/autostart', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({enabled:!d.enabled})});
  refreshAutostart();
}
async function toggleDemo() { await patchConfig({demo_mode: !curCfg.demo_mode}); loadState(); }
async function stepCarousel(delta) { await fetch(delta > 0 ? '/api/carousel/next' : '/api/carousel/prev', {method:'POST'}); }

async function loadAgentsSelect() {
  const r = await fetch('/api/supported-agents');
  const d = await r.json();
  const sel = document.getElementById('pProv');
  (d.agents || []).forEach(a => {
    const o = document.createElement('option');
    o.value = a.provider; o.textContent = a.display_name;
    sel.appendChild(o);
  });
}
async function pushTestAgent() {
  const prov = document.getElementById('pProv').value;
  const proj = document.getElementById('pProj').value.trim() || 'demo-project';
  await fetch('/api/agent', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({
      agent_id: 'studio:' + proj,
      provider: prov,
      workspace: proj,
      status: document.getElementById('pStatus').value,
      task_title: proj,
      important_prompt: document.getElementById('pPrompt').value,
      step_count: 12,
      current_step_label: 'Step 12',
      quota: {has_limit:true, quota_5h:79, quota_7d:62, reset_5h:'3h 10m', reset_7d:'4天 1时'}
    })
  });
}

setInterval(() => { document.getElementById('preview').src = '/frame.jpg?t=' + Date.now(); }, 700);
setInterval(loadState, 1500);
loadWidgetsAndIcons(); loadState(); loadPets(); refreshAutostart(); loadAgentsSelect();
</script>
</body>
</html>
"""


def _normalize_hook_payload(provider_raw: str, body: dict[str, Any]) -> dict[str, Any]:
    spec = resolve_agent_spec(provider_raw)
    status = str(
        body.get("status")
        or body.get("state")
        or body.get("hook_event_name")
        or "working"
    ).lower()
    if "permission" in status or "approval" in status:
        status = "needs_approval"
    elif "notification" in status or "input" in status or "question" in status:
        status = "needs_input"
    elif "stop" in status or "done" in status or "complete" in status:
        status = "done"
    elif "error" in status or "fail" in status:
        status = "error"
    elif "start" in status or "tool" in status or "work" in status:
        status = "working"

    out: dict[str, Any] = {
        "agent_id": body.get("agent_id") or body.get("session_id") or f"hook:{spec.provider}",
        "provider": spec.provider,
        "display_name": body.get("display_name") or body.get("agent") or spec.display_name,
        "status": status,
        "task_title": body.get("task_title") or body.get("title") or body.get("project") or f"{spec.display_name} 任务",
        "important_prompt": (
            body.get("important_prompt")
            or body.get("prompt")
            or body.get("message")
            or body.get("reason")
            or body.get("tool_name")
            or ""
        ),
        "model_name": body.get("model_name") or body.get("model") or "",
        "workspace": body.get("workspace") or body.get("cwd") or "",
        "step_count": int(body.get("step_count") or 0),
        "current_step_label": str(body.get("current_step_label") or ""),
        "remove": bool(body.get("remove", False)),
    }
    if isinstance(body.get("quota"), dict):
        out["quota"] = body["quota"]
    elif body.get("quota_5h") is not None or body.get("quota_7d") is not None:
        out["quota"] = {
            "has_limit": True,
            "quota_5h": body.get("quota_5h"),
            "quota_7d": body.get("quota_7d"),
            "reset_5h": body.get("reset_5h", ""),
            "reset_7d": body.get("reset_7d", ""),
        }
    return out


def start_web_server(
    host: str,
    port: int,
    frame_buffer: FrameBuffer,
    config_mgr: ConfigManager,
    aggregator: AgentAggregator,
    pet_engine: Optional[PetEngine] = None,
    on_config_updated: Optional[Callable[[], None]] = None,
) -> ThreadingHTTPServer:
    """Create and start the background ThreadingHTTPServer."""
    pe = pet_engine or PetEngine()
    theme_preview_cache: dict[str, bytes] = {}
    widget_preview_cache: dict[tuple[str, str], bytes] = {}
    icon_png_cache: dict[str, bytes] = {}

    def _render_theme_thumb(theme_id: str) -> bytes:
        if theme_id in theme_preview_cache:
            return theme_preview_cache[theme_id]
        now = time.time()
        demo = build_demo_agents(now=now)[:2]
        wx = WeatherInfo(city="杭州市", temp_c=14.0, temp_min_c=9.0, temp_max_c=17.0, condition_zh="晴间多云", icon_key="partly_cloudy", location_source="gps", updated_at=now)
        snap = DisplaySnapshot(now_ts=now, weather=wx, agents=demo, active_index=0, usb_connected=True)
        img = render_frame(snap, theme_name=theme_id, pet_engine=pe, pet_id="default_futaba", pet_position="agent_br")
        small = img.resize((640, 154), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        small.save(buf, format="JPEG", quality=84)
        data = buf.getvalue()
        theme_preview_cache[theme_id] = data
        return data

    def _render_widget_thumb(wtype: str, theme_id: str) -> bytes:
        key = (theme_id, wtype)
        if key in widget_preview_cache:
            return widget_preview_cache[key]
        img = render_widget_thumbnail(wtype, theme_name=theme_id, pet_engine=pe)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
        data = buf.getvalue()
        if len(widget_preview_cache) > 200:
            widget_preview_cache.clear()
        widget_preview_cache[key] = data
        return data

    def _render_icon_png(key: str) -> bytes:
        if key in icon_png_cache:
            return icon_png_cache[key]
        im = render_widget_icon(key, 36, "#1E2328")
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        data = buf.getvalue()
        icon_png_cache[key] = data
        return data

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_bytes(self, code: int, content_type: str, data: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store, max-age=0")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, code: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(code, "application/json; charset=utf-8", body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 15_000_000))
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}

        def do_GET(self) -> None:  # noqa: N802
            parts = self.path.split("?", 1)
            path = parts[0]
            qs = parse_qs(parts[1]) if len(parts) > 1 else {}

            if path == "/":
                self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", _STUDIO_HTML.encode("utf-8"))
            elif path == "/frame.jpg":
                jpg = frame_buffer.get_jpeg()
                if not jpg:
                    self._send_bytes(HTTPStatus.SERVICE_UNAVAILABLE, "text/plain", b"Rendering")
                else:
                    self._send_bytes(HTTPStatus.OK, "image/jpeg", jpg)
            elif path == "/frame.png":
                png = frame_buffer.get_png()
                if not png:
                    self._send_bytes(HTTPStatus.SERVICE_UNAVAILABLE, "text/plain", b"Rendering")
                else:
                    self._send_bytes(HTTPStatus.OK, "image/png", png)
            elif path == "/api/state":
                state = frame_buffer.get_snapshot_dict()
                state["config"] = config_mgr.to_dict()
                self._send_json(HTTPStatus.OK, state)
            elif path == "/api/export-config":
                self._send_json(HTTPStatus.OK, config_mgr.to_dict())
            elif path == "/api/widgets":
                out = []
                for w in WIDGET_CATALOG:
                    d = dict(w.__dict__)
                    d["default_icon"] = DEFAULT_WIDGET_ICONS.get(w.widget_type, "sparkle")
                    d["schema"] = get_widget_schema(w.widget_type)
                    out.append(d)
                self._send_json(HTTPStatus.OK, {"widgets": out})
            elif path == "/api/widget-icons":
                self._send_json(HTTPStatus.OK, {"icons": list(WIDGET_ICON_KEYS)})
            elif path.startswith("/api/widget-icon/") and path.endswith(".png"):
                key = unquote(path[len("/api/widget-icon/") : -4])
                self._send_bytes(HTTPStatus.OK, "image/png", _render_icon_png(key))
            elif path.startswith("/api/widget-preview/") and path.endswith(".jpg"):
                wtype = unquote(path[len("/api/widget-preview/") : -4])
                tid = (qs.get("theme") or [config_mgr.get().theme])[0]
                self._send_bytes(HTTPStatus.OK, "image/jpeg", _render_widget_thumb(wtype, tid))
            elif path == "/api/themes":
                self._send_json(HTTPStatus.OK, {"themes": [t.to_dict() for t in list_all_themes()]})
            elif path.startswith("/api/theme-preview/") and path.endswith(".jpg"):
                tid = unquote(path[len("/api/theme-preview/") : -4])
                get_design_theme(tid)
                self._send_bytes(HTTPStatus.OK, "image/jpeg", _render_theme_thumb(tid))
            elif path == "/api/pets":
                pets = []
                for p in pe.list_pets():
                    p["preview_url"] = pe.get_preview_data_url(p["pet_id"])
                    pets.append(p)
                self._send_json(HTTPStatus.OK, {"pets": pets})
            elif path == "/api/autostart":
                self._send_json(HTTPStatus.OK, {"enabled": get_autostart_enabled()})
            elif path == "/api/supported-agents":
                snap = frame_buffer.get_snapshot_dict()
                active_provs = {str(a.get("provider", "")).lower() for a in (snap.get("agents") or [])}
                items = [
                    {
                        "provider": sp.provider,
                        "display_name": sp.display_name,
                        "monogram": sp.monogram,
                        "brand_color": sp.brand_color,
                        "has_quota_hint": sp.has_quota_hint,
                        "detected": sp.provider in active_provs,
                    }
                    for sp in AGENT_REGISTRY
                ]
                self._send_json(HTTPStatus.OK, {"count": len(items), "agents": items})
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            try:
                if path == "/api/config" or path == "/api/import-config":
                    patch = self._read_json()
                    if patch.pop("reset_layout", False):
                        from .config import default_layout

                        patch["layout"] = default_layout()
                    config_mgr.update(patch)
                    if on_config_updated:
                        on_config_updated()
                    aggregator.poll_once()
                    self._send_json(HTTPStatus.OK, {"ok": True, "config": config_mgr.to_dict()})
                elif path.startswith("/api/preset/"):
                    pid = unquote(path[len("/api/preset/") :].strip("/"))
                    preset = LAYOUT_PRESETS.get(pid)
                    if not preset:
                        raise ValueError("unknown preset")
                    config_mgr.update({"layout": preset["layout"]})
                    if on_config_updated:
                        on_config_updated()
                    self._send_json(HTTPStatus.OK, {"ok": True, "config": config_mgr.to_dict()})
                elif path == "/api/themes/import":
                    body = self._read_json()
                    dt = import_design_md_theme(str(body.get("slug") or body.get("url") or ""))
                    theme_preview_cache.pop(dt.theme_id, None)
                    self._send_json(HTTPStatus.OK, {"ok": True, "theme": dt.to_dict()})
                elif path == "/api/pets/import":
                    body = self._read_json()
                    if body.get("url"):
                        pet = pe.import_from_petdex_url(str(body["url"]))
                    elif body.get("data_b64") and body.get("filename"):
                        raw = base64.b64decode(body["data_b64"])
                        pet = pe.import_pet_bytes(str(body["filename"]), raw, str(body.get("display_name") or ""))
                    else:
                        raise ValueError("缺少文件")
                    self._send_json(HTTPStatus.OK, {"ok": True, "pet": pet})
                elif path == "/api/autostart":
                    body = self._read_json()
                    en = set_autostart_enabled(bool(body.get("enabled", True)))
                    self._send_json(HTTPStatus.OK, {"ok": True, "enabled": en})
                elif path == "/api/agent":
                    body = self._read_json()
                    if body.get("remove"):
                        ok = aggregator.custom_store.remove_agent(str(body.get("agent_id") or ""))
                        aggregator.poll_once()
                        self._send_json(HTTPStatus.OK, {"ok": ok})
                    else:
                        st = aggregator.custom_store.upsert_agent(body)
                        aggregator.poll_once()
                        self._send_json(HTTPStatus.OK, {"ok": True, "agent": st.to_dict()})
                elif path.startswith("/api/hook/"):
                    prov_raw = unquote(path[len("/api/hook/") :].strip("/"))
                    body = self._read_json()
                    norm = _normalize_hook_payload(prov_raw or "custom", body)
                    if norm.get("remove"):
                        ok = aggregator.custom_store.remove_agent(str(norm["agent_id"]))
                        aggregator.poll_once()
                        self._send_json(HTTPStatus.OK, {"ok": ok})
                    else:
                        st = aggregator.custom_store.upsert_agent(norm)
                        aggregator.poll_once()
                        self._send_json(HTTPStatus.OK, {"ok": True, "agent": st.to_dict()})
                elif path == "/api/quota":
                    body = self._read_json()
                    prov = resolve_agent_spec(str(body.get("provider") or "custom")).provider
                    q = aggregator.custom_store.set_quota_override(prov, body)
                    aggregator.poll_once()
                    self._send_json(HTTPStatus.OK, {"ok": True, "quota": q.to_dict()})
                elif path == "/api/carousel/next":
                    idx = aggregator.step(1)
                    self._send_json(HTTPStatus.OK, {"ok": True, "active_index": idx})
                elif path == "/api/carousel/prev":
                    idx = aggregator.step(-1)
                    self._send_json(HTTPStatus.OK, {"ok": True, "active_index": idx})
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, name="web-server", daemon=True)
    t.start()
    return server
