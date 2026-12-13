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
from .config import ConfigManager, LAYOUT_PRESETS, convert_columns_to_freeform, get_app_data_dir
from .design_themes import get_design_theme, import_design_md_theme, list_all_themes
from .models import DisplaySnapshot, WeatherInfo
from .pet_engine import PetEngine
from .renderer.canvas import render_frame, render_widget_thumbnail
from .renderer.widget_icons import DEFAULT_WIDGET_ICONS, WIDGET_ICON_KEYS, render_widget_icon
from .web_widget_engine import WEB_WIDGET_TEMPLATES
from .widgets import WIDGET_CATALOG, get_widget_schema


class FrameBuffer:
    """Thread-safe holder for the latest rendered 1920x462 image + on-demand JPEG/PNG bytes."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._jpeg: Optional[bytes] = None
        self._png: Optional[bytes] = None
        self._image: Optional[Image.Image] = None
        self._snapshot: Optional[DisplaySnapshot] = None
        self._extra_state: dict[str, Any] = {}
        self._seq: int = 0

    def update(
        self,
        img: Image.Image,
        jpeg_bytes: Optional[bytes],
        snap: DisplaySnapshot,
        extra_state: Optional[dict[str, Any]] = None,
    ) -> None:
        with self._lock:
            self._image = img
            self._jpeg = jpeg_bytes
            self._png = None
            self._snapshot = snap
            self._seq += 1
            if isinstance(extra_state, dict):
                self._extra_state = dict(extra_state)
            self._cond.notify_all()

    def get_image(self) -> Optional[Image.Image]:
        with self._lock:
            return self._image

    def get_jpeg(self) -> bytes:
        with self._lock:
            if self._jpeg:
                return self._jpeg
            if self._image is None:
                return b""
            out = io.BytesIO()
            self._image.save(out, format="JPEG", quality=86, subsampling=2, progressive=False)
            self._jpeg = out.getvalue()
            return self._jpeg

    def wait_for_jpeg(self, last_seq: int, timeout: float = 1.0) -> tuple[int, bytes]:
        with self._lock:
            if self._seq == last_seq:
                self._cond.wait(timeout=timeout)
            seq = self._seq
            jpg = self.get_jpeg()
            return seq, jpg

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
                out: dict[str, Any] = {}
            else:
                out = self._snapshot.to_dict()
            if self._extra_state:
                out.update(self._extra_state)
            return out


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
  .preview-wrap { position:relative; }
  .preview-img { width:100%; height:auto; display:block; border-radius:12px; aspect-ratio:1920/462; object-fit:fill; background:#e4e5e0; }
  .preview-overlay { position:absolute; inset:0; border-radius:12px; overflow:hidden; pointer-events:none; }
  .preview-overlay.active { pointer-events:auto; }
  .preview-bar { display:flex; justify-content:space-between; align-items:center; gap:8px; margin-top:8px; font-size:12px; color:var(--muted); flex-wrap:wrap; }
  .upd-banner { display:none; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; padding:11px 16px; border-radius:14px; background:linear-gradient(135deg,#eff6ff,#f5f3ff); border:1.5px solid #93c5fd; margin-bottom:12px; box-shadow:0 6px 18px rgba(26,115,232,.10); }
  .upd-banner.show { display:flex; }
  .upd-prog { width:160px; height:7px; border-radius:99px; background:#dbeafe; overflow:hidden; display:none; }
  .upd-prog-bar { height:100%; width:0%; background:var(--accent); transition:width .2s; }
  .tabs { display:flex; gap:8px; margin-bottom:12px; flex-wrap:wrap; }
  .tab-btn { padding:8px 20px; border-radius:11px; border:1px solid var(--line); background:rgba(255,255,255,0.68); color:var(--muted); font-weight:600; font-size:13px; cursor:pointer; transition:.15s; }
  .tab-btn.active { background:var(--accent); color:#fff; border-color:var(--accent); }
  .panel { display:none; } .panel.active { display:block; }
  .grid2 { display:grid; grid-template-columns:repeat(auto-fit,minmax(300px,1fr)); gap:14px; }
  .subcard { background:rgba(255,255,255,0.66); border:1px solid var(--line); border-radius:14px; padding:14px; }
  label { display:block; font-size:12px; color:var(--muted); margin:8px 0 4px; }
  input, select, button, textarea { font-family:inherit; font-size:13px; border-radius:9px; border:1px solid var(--line); padding:7px 10px; background:#fff; color:var(--ink); }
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

  /* Freeform Visual Canvas (1920x462 scaled) */
  .backdrop-strip { display:flex; flex-wrap:wrap; gap:8px; align-items:center; padding:10px 12px; border-radius:12px; background:rgba(248,250,252,0.86); border:1px solid var(--line); margin-bottom:10px; }
  .ff-stage { position:relative; width:100%; aspect-ratio:1920/462; border-radius:12px; overflow:hidden; border:2px solid #94a3b8; background:#0f172a; user-select:none; margin-bottom:10px; }
  .ff-underlay { position:absolute; inset:0; width:100%; height:100%; object-fit:fill; opacity:0.65; pointer-events:none; }
  .ff-layer { position:absolute; border:1.5px dashed rgba(255,255,255,0.68); background:rgba(26,115,232,0.08); border-radius:8px; cursor:move; display:flex; align-items:flex-start; justify-content:space-between; padding:3px 6px; color:#fff; text-shadow:0 1px 3px rgba(0,0,0,.95); font-size:11px; font-weight:700; overflow:hidden; transition:background .1s, border-color .1s; }
  .ff-layer:hover { background:rgba(26,115,232,0.18); border-color:#fff; }
  .ff-layer.selected { border:2px solid #f59e0b; background:rgba(245,158,11,0.18); box-shadow:0 0 0 2px rgba(245,158,11,.35); }
  .ff-resize { position:absolute; right:0; bottom:0; width:14px; height:14px; background:#f59e0b; cursor:nwse-resize; border-top-left-radius:4px; opacity:0.85; }

  /* Scenes & Rules */
  .scenes-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(215px,1fr)); gap:10px; margin:10px 0 14px; }
  .sc-card { background:#fff; border:2px solid var(--line); border-radius:13px; padding:10px; cursor:pointer; transition:.15s; }
  .sc-card.active { border-color:var(--accent); background:#eff6ff; }
  .rule-row { display:flex; flex-wrap:wrap; gap:8px; align-items:center; padding:8px 10px; background:#fff; border:1px solid var(--line); border-radius:11px; margin-bottom:7px; }
  .ctx-strip { display:flex; flex-wrap:wrap; gap:10px; padding:9px 12px; border-radius:11px; background:#f1f5f9; border:1px solid var(--line); font-size:12px; color:var(--muted); margin-bottom:10px; }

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
    <div class="row">
      <h1>Trofeo Glance</h1>
      <select id="hdrSceneSel" onchange="activateScene(this.value)" style="padding:5px 10px;font-weight:600;"></select>
      <button id="sceneLockBtn" class="chip-toggle" onclick="toggleSceneLock()">自动切换</button>
    </div>
    <div class="row">
      <div class="pill"><span id="usbDot" class="dot"></span><span id="usbText">检测中</span></div>
      <button id="wakeUsbBtn" class="btn" onclick="wakeUsbScreen()" title="软件复位并唤醒卡死的 USB 副屏（等效重插）">⚡ 唤醒屏幕</button>
      <button class="btn" onclick="stepCarousel(-1)">◀</button>
      <button class="btn" onclick="stepCarousel(1)">▶</button>
      <button class="btn" id="demoBtn" onclick="toggleDemo()">演示</button>
    </div>
  </header>

  <div id="updateBanner" class="upd-banner">
    <div class="row" style="gap:10px;">
      <b id="updTitle" style="color:#1e3a8a;font-size:13px;">发现新版本</b>
      <span id="updDesc" style="font-size:12px;color:#475569;"></span>
      <div id="updProgWrap" class="upd-prog"><div id="updProgBar" class="upd-prog-bar"></div></div>
    </div>
    <div class="row">
      <button id="updInstallBtn" class="btn primary" style="padding:5px 12px;font-size:12px;" onclick="installUpdate()">一键下载安装</button>
      <button id="updIgnoreBtn" class="btn" style="padding:5px 10px;font-size:12px;" onclick="ignoreUpdate()">忽略此版本</button>
      <button class="btn" style="padding:5px 9px;font-size:12px;" onclick="dismissUpdateBanner()">稍后</button>
    </div>
  </div>

  <div class="glass-card">
    <div id="previewWrap" class="preview-wrap">
      <img id="preview" class="preview-img" src="/frame.jpg" alt="Preview" />
      <div id="topFfOverlay" class="preview-overlay"></div>
    </div>
    <div class="preview-bar">
      <span id="dragHintLbl">提示：开启自由画布后，可直接在上方屏幕预览中鼠标拖拽时钟、宠物和任意卡片的位置与大小</span>
      <div class="row">
        <button id="topFreeDragBtn" class="chip-toggle" onclick="toggleTopFreeDrag()">开启全元素鼠标拖拽</button>
      </div>
    </div>
  </div>

  <div class="tabs">
    <button class="tab-btn active" onclick="openTab('tabLayout', this)">布局与画布</button>
    <button class="tab-btn" onclick="openTab('tabScenes', this)">场景与规则</button>
    <button class="tab-btn" onclick="openTab('tabThemes', this)">主题</button>
    <button class="tab-btn" onclick="openTab('tabPets', this)">宠物</button>
    <button class="tab-btn" onclick="openTab('tabHardware', this)">设置</button>
  </div>

  <!-- Tab 1: Dual-Mode Layout (Columns + Freeform Layers) + Backdrop Strip + Inspector -->
  <div id="tabLayout" class="panel active glass-card">
    <div class="row" style="justify-content:space-between;margin-bottom:8px;">
      <div class="row">
        <button id="modeColBtn" class="chip-toggle on" onclick="setLayoutMode('columns')">分栏网格</button>
        <button id="modeFfBtn" class="chip-toggle" onclick="setLayoutMode('freeform')">自由画布</button>
        <button class="btn" onclick="convertToFreeform()">分栏转自由图层</button>
        <span id="colPresetBtns" class="row">
          <button class="btn" onclick="addColumn()">+ 分栏</button>
          <button class="btn" onclick="applyPreset('classic_3col')">经典三栏</button>
          <button class="btn" onclick="applyPreset('geek_2x2')">极客 2×2</button>
          <button class="btn" onclick="applyPreset('dual_board_2x2')">双屏看板</button>
          <button class="btn" onclick="applyPreset('focus_2col')">纯净双栏</button>
        </span>
        <button class="btn primary" onclick="saveLayout()">应用</button>
      </div>
      <div id="targetColWrap" class="row" style="font-size:12px;color:var(--muted);">
        <span>目标栏</span>
        <select id="targetColSel" style="width:auto;"></select>
      </div>
    </div>

    <div class="backdrop-strip">
      <b style="font-size:12px;">背景层</b>
      <select id="bdType" onchange="saveBackdrop()">
        <option value="theme">主题底纹</option>
        <option value="living_window">真实天气昼夜全景窗</option>
        <option value="media_file">动态 GIF / 视频 / 图片</option>
        <option value="solid">纯色画布</option>
      </select>
      <select id="bdStyle" onchange="saveBackdrop()">
        <option value="city_window">都市窗台</option>
        <option value="japanese_eaves">日式屋檐</option>
        <option value="mountain_sea">山海远景</option>
      </select>
      <select id="bdWeather" onchange="saveBackdrop()">
        <option value="auto">实况天气</option><option value="sun">晴</option><option value="cloudy">多云</option>
        <option value="rain">雨景</option><option value="storm">雷雨</option><option value="snow">雪景</option><option value="fog">薄雾</option>
      </select>
      <select id="bdTime" onchange="saveBackdrop()">
        <option value="auto">实时昼夜</option><option value="dawn">清晨</option><option value="day">白昼</option><option value="sunset">傍晚</option><option value="night">深夜</option>
      </select>
      <input id="bdColor" type="color" value="#10141E" onchange="saveBackdrop()" style="width:42px;height:30px;padding:2px;" />
      <select id="bdAsset" onchange="saveBackdrop()" style="max-width:160px;"></select>
      <input id="bdUploadFile" type="file" accept=".png,.jpg,.jpeg,.webp,.gif,.mp4,.webm" style="max-width:190px;padding:4px;" onchange="uploadBackdropAsset()" />
      <span style="font-size:12px;color:var(--muted);">压暗</span>
      <input id="bdDim" type="range" min="0" max="75" step="5" value="0" style="width:85px;" onchange="saveBackdrop()" />
    </div>

    <div id="colsBoard" class="cols-board"></div>
    <div id="freeformWrap" style="display:none;">
      <div id="ffStage" class="ff-stage">
        <img id="ffUnderlay" class="ff-underlay" src="/frame.jpg" alt="" />
        <div id="ffLayersDom"></div>
      </div>
    </div>
    <div id="modInspector" class="inspector"></div>
    <div id="widgetLib" class="widget-lib"></div>
  </div>

  <!-- Tab 2: Scenes & Auto-Switch Rules -->
  <div id="tabScenes" class="panel glass-card">
    <div class="ctx-strip">
      <span>当前生效：<b id="ctxSceneLbl">—</b></span>
      <span>原因：<b id="ctxReasonLbl">—</b></span>
      <span>前台窗口：<b id="ctxProcLbl">—</b></span>
      <span>闲置：<b id="ctxIdleLbl">0s</b></span>
      <span>媒体：<b id="ctxMediaLbl">未播放</b></span>
      <span>频谱引擎：<b id="ctxAudioLbl">—</b></span>
    </div>

    <div class="row" style="justify-content:space-between;margin-bottom:8px;">
      <b>我的场景预设（每个场景独立保存背景、主题、布局与帧率）</b>
      <div class="row">
        <button class="btn" onclick="createNewScene()">+ 新建空白场景</button>
        <button class="btn" onclick="duplicateActiveScene()">复制当前场景</button>
      </div>
    </div>
    <div id="scenesGrid" class="scenes-grid"></div>

    <div class="row" style="justify-content:space-between;margin:14px 0 8px;">
      <div class="row">
        <b>自动场景切换规则</b>
        <button id="autoRuleToggle" class="chip-toggle on" onclick="toggleAutoScene()">✓ 已开启自动规则</button>
        <button id="urgentBannerToggle" class="chip-toggle on" onclick="toggleUrgentBanner()">✓ AI紧急事件5秒顶部横幅</button>
      </div>
      <div class="row">
        <button class="btn" onclick="addRule()">+ 添加规则</button>
        <button class="btn primary" onclick="saveScenesAndRules()">保存规则</button>
      </div>
    </div>
    <div id="rulesList"></div>
  </div>

  <!-- Tab 3: Themes -->
  <div id="tabThemes" class="panel glass-card">
    <div class="row" style="justify-content:flex-end;">
      <input id="mdSlug" placeholder="awesome-design-md slug" style="width:220px;" />
      <button class="btn primary" onclick="importDesignMd()">导入</button>
    </div>
    <div id="themesGrid" class="themes-grid"></div>
  </div>

  <!-- Tab 4: Pets -->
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

  <!-- Tab 5: Settings -->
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
            <label>帧率适配</label>
            <select id="fps_mode" onchange="saveHwCfg()">
              <option value="max">屏幕最大帧率自适应 (推荐)</option>
              <option value="custom">自定义帧率</option>
            </select>
          </div>
          <div style="flex:1">
            <label>目标帧率上限 (1-60 FPS)</label>
            <input id="fps" type="number" min="1" max="60" value="60" onchange="saveHwCfg()" />
          </div>
        </div>
        <div class="row" style="margin-top:8px;justify-content:space-between;">
          <button id="smoothInterpBtn" class="chip-toggle on" onclick="toggleSmoothInterp()">✓ 原速 60 帧丝滑补帧</button>
          <div class="row">
            <button class="btn" onclick="wakeUsbScreen()">⚡ 一键唤醒屏幕</button>
            <button class="btn" onclick="probeHardwareFps()">探测屏幕最大帧率</button>
          </div>
        </div>
        <div id="probeResult" style="font-size:11px;color:var(--muted);margin-top:4px;text-align:right;">—</div>
        <div class="row" style="margin-top:8px;align-items:flex-end;">
          <div style="flex:1">
            <label>小屏字号缩放 <span id="fontScaleLbl">100%</span></label>
            <input id="font_scale" type="range" min="75" max="150" step="5" value="100" oninput="document.getElementById('fontScaleLbl').textContent=this.value+'%'" onchange="saveHwCfg()" />
          </div>
          <button id="fontBoldBtn" class="chip-toggle" onclick="toggleGlobalBold()">全局字体加粗</button>
        </div>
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
        <div class="row" style="margin-top:6px;">
          <div style="flex:1">
            <label>天气城市 (空=GPS)</label>
            <input id="weather_city" placeholder="GPS 自动" style="width:100%;" />
          </div>
          <div style="flex:1">
            <label>歌词偏移 (ms)</label>
            <input id="media_lyrics_offset_ms" type="number" min="-15000" max="15000" step="100" value="0" onchange="saveHwCfg()" />
          </div>
        </div>
        <div class="row" style="margin-top:10px;justify-content:space-between;">
          <button id="onlineLyricsBtn" class="chip-toggle on" onclick="toggleOnlineLyrics()">✓ 在线匹配同步歌词</button>
          <button class="btn primary" onclick="saveHwCfg()">保存设置</button>
        </div>
        <div class="row" style="margin-top:12px;justify-content:space-between;">
          <span style="font-size:12px;font-weight:600;">开机静默自启</span>
          <button id="autoStartBtn" class="btn primary" onclick="toggleAutostart()">...</button>
        </div>
        <div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--line);">
          <div class="row" style="justify-content:space-between;">
            <span style="font-size:12px;font-weight:600;">软件版本 <span id="curVerLbl">v3.1.2</span></span>
            <div class="row">
              <button id="autoUpdBtn" class="chip-toggle on" onclick="toggleAutoUpdate()">✓ 自动推送更新</button>
              <button class="btn" onclick="checkForUpdates()">检查更新</button>
            </div>
          </div>
          <div id="updSetMsg" style="font-size:11px;color:var(--muted);margin-top:6px;">—</div>
          <div class="row" style="margin-top:8px;justify-content:space-between;">
            <span id="daemonHealthLbl" style="font-size:11px;color:var(--muted);">后台守护: 检测中</span>
            <div class="row">
              <button class="btn" style="padding:4px 10px;font-size:12px;" onclick="restartDaemon()">重启后台</button>
              <button class="btn" style="padding:4px 10px;font-size:12px;color:#b91c1c;" onclick="shutdownDaemon()">彻底退出</button>
            </div>
          </div>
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
let curFreeform = [];
let curScenes = [];
let curRules = [];
let curAssets = [];
let webTemplates = [];
let widgetCatalog = [];
let widgetIcons = [];
let themesLoaded = false;
let dragPayload = null;
let selLoc = {colIdx: 1, modIdx: 0};
let selLayerIdx = 0;
let updateDismissedVer = '';
let lastDragClientY = -1;
let autoScrollRaf = null;

function startDragAutoScroll() {
  if (autoScrollRaf) return;
  const tick = () => {
    if (!dragPayload) { autoScrollRaf = null; return; }
    if (lastDragClientY >= 0) {
      if (lastDragClientY < 165) {
        window.scrollBy(0, -Math.max(6, Math.round((165 - lastDragClientY) * 0.24)));
      } else if (lastDragClientY > window.innerHeight - 120) {
        window.scrollBy(0, Math.max(6, Math.round((lastDragClientY - (window.innerHeight - 120)) * 0.24)));
      }
    }
    autoScrollRaf = requestAnimationFrame(tick);
  };
  autoScrollRaf = requestAnimationFrame(tick);
}
function stopDragAutoScroll() {
  lastDragClientY = -1;
  if (autoScrollRaf) { cancelAnimationFrame(autoScrollRaf); autoScrollRaf = null; }
}
window.addEventListener('dragover', (e) => {
  if (dragPayload) {
    lastDragClientY = e.clientY;
    startDragAutoScroll();
  }
});
window.addEventListener('dragend', () => { dragPayload = null; stopDragAutoScroll(); });
window.addEventListener('drop', () => { stopDragAutoScroll(); });

function openTab(id, btn) {
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
  document.getElementById(id).classList.add('active');
  btn.classList.add('active');
  if (id === 'tabThemes' && !themesLoaded) { themesLoaded = true; loadThemes(); }
  if (id === 'tabScenes') { loadScenesAndContext(); }
}

async function loadState() {
  try {
    const r = await fetch('/api/state');
    const s = await r.json();
    document.getElementById('usbDot').className = 'dot ' + (s.usb_connected ? 'ok' : 'warn');
    const pf = s.perf || {};
    let usbLbl = s.usb_connected ? '已连接' : '预览';
    if (s.usb_connected && pf.usb_fps) {
      usbLbl = `已连接 · ${pf.usb_fps} FPS`;
    } else if (pf.render_fps) {
      usbLbl = `${usbLbl} · ${pf.render_fps} FPS`;
    }
    const usbTxtEl = document.getElementById('usbText');
    usbTxtEl.textContent = usbLbl;
    usbTxtEl.parentElement.title = `面板 ${pf.panel_refresh_hz||60}Hz | 目标 ${pf.target_fps||'-'} FPS | USB实测上限 ${pf.usb_max_fps||'-'} FPS | 渲染 ${pf.render_ms||'-'}ms | USB ${pf.usb_ms||'-'}ms (写 ${pf.usb_write_ms||'-'}ms + 回执 ${pf.usb_ack_ms||'-'}ms, ${pf.jpeg_kb||'-'}KB)`;
    const wakeBtn = document.getElementById('wakeUsbBtn');
    if (wakeBtn && !wakeBtn.disabled) {
      wakeBtn.style.borderColor = s.usb_connected ? '' : 'var(--warn)';
      wakeBtn.style.color = s.usb_connected ? '' : 'var(--warn)';
    }
    if (s.config && !curCfg.theme) {
      applyConfigToLocal(s.config);
    }
    if (s.update) renderUpdateState(s.update);
    refreshDaemonHealth();
    document.getElementById('demoBtn').textContent = s.demo_mode ? '实况' : '演示';
  } catch (e) {}
}

function renderUpdateState(u) {
  const cv = document.getElementById('curVerLbl');
  if (cv && u.current_version) cv.textContent = 'v' + u.current_version;
  const sm = document.getElementById('updSetMsg');
  if (sm) sm.textContent = u.status_text || '已是最新版本';
  const banner = document.getElementById('updateBanner');
  if (!banner) return;
  const activeOp = (u.status === 'downloading' || u.status === 'installing' || u.status === 'ready');
  const showBanner = activeOp || (u.should_prompt && u.latest_version !== updateDismissedVer);
  banner.className = 'upd-banner' + (showBanner ? ' show' : '');
  if (!showBanner) return;

  document.getElementById('updTitle').textContent = activeOp
    ? (u.status_text || '正在更新…')
    : `🚀 发现新版本 v${u.latest_version}（当前 v${u.current_version}）`;
  document.getElementById('updDesc').textContent = activeOp
    ? (u.asset_name || '')
    : (u.release_name || '点击一键下载并自动安装重启');
  const pw = document.getElementById('updProgWrap');
  const pb = document.getElementById('updProgBar');
  if (u.status === 'downloading' || u.status === 'installing') {
    pw.style.display = 'block';
    pb.style.width = (u.progress_pct || 0) + '%';
    document.getElementById('updInstallBtn').disabled = true;
    document.getElementById('updIgnoreBtn').style.display = 'none';
  } else {
    pw.style.display = 'none';
    document.getElementById('updInstallBtn').disabled = false;
    document.getElementById('updIgnoreBtn').style.display = 'inline-block';
  }
}
async function checkForUpdates() {
  const sm = document.getElementById('updSetMsg');
  if (sm) sm.textContent = '正在检查 GitHub 最新版本…';
  try {
    const r = await fetch('/api/update/check', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
    const d = await r.json();
    updateDismissedVer = '';
    if (d.update) renderUpdateState(d.update);
  } catch (e) { if (sm) sm.textContent = '检查更新失败'; }
}
async function ignoreUpdate() {
  const r = await fetch('/api/update/ignore', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
  const d = await r.json();
  if (d.update) renderUpdateState(d.update);
}
async function installUpdate() {
  const r = await fetch('/api/update/install', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
  const d = await r.json();
  if (d.update) renderUpdateState(d.update);
}
function dismissUpdateBanner() {
  const txt = document.getElementById('updTitle').textContent || '';
  const m = txt.match(/v([\\d.]+)/);
  if (m) updateDismissedVer = m[1];
  document.getElementById('updateBanner').className = 'upd-banner';
}
async function toggleAutoUpdate() {
  await patchConfig({auto_check_updates: !(curCfg.auto_check_updates !== false)});
  syncFormFromCfg();
}
async function refreshDaemonHealth() {
  try {
    const r = await fetch('/api/health');
    const h = await r.json();
    const el = document.getElementById('daemonHealthLbl');
    if (el && h.ok) {
      el.textContent = `后台守护: PID ${h.pid || '-'} · 心跳 ${h.heartbeat_age_s ?? 0}s`;
    }
  } catch (e) {}
}
async function restartDaemon() {
  const el = document.getElementById('daemonHealthLbl');
  if (el) el.textContent = '正在重启后台屏幕服务…';
  try {
    await fetch('/api/daemon/restart', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
    setTimeout(() => { loadState(); refreshDaemonHealth(); }, 2500);
  } catch (e) {}
}
async function shutdownDaemon() {
  if (!confirm('确认彻底退出后台屏幕服务？退出后副屏将停止刷新，下次打开 Studio 会自动重新启动。')) return;
  try {
    await fetch('/api/daemon/shutdown', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
    const el = document.getElementById('daemonHealthLbl');
    if (el) el.textContent = '后台屏幕服务已彻底退出';
  } catch (e) {}
}

function applyConfigToLocal(cfg) {
  curCfg = cfg;
  curLayout = JSON.parse(JSON.stringify(curCfg.layout || []));
  curFreeform = JSON.parse(JSON.stringify(curCfg.freeform_layers || []));
  curScenes = JSON.parse(JSON.stringify(curCfg.scenes || []));
  curRules = JSON.parse(JSON.stringify(curCfg.scene_rules || []));
  syncFormFromCfg();
  renderHeaderScenes();
  renderLayoutView();
  renderWidgetLib();
  renderInspector();
  renderScenesTab();
}

function syncFormFromCfg() {
  document.getElementById('brightness').value = curCfg.brightness ?? 100;
  document.getElementById('briLbl').textContent = (curCfg.brightness ?? 100) + '%';
  document.getElementById('frost_blur').value = curCfg.frost_blur ?? 12;
  document.getElementById('blurLbl').textContent = (curCfg.frost_blur ?? 12) + 'px';
  const op = Math.round((curCfg.frost_opacity ?? 0.74) * 100);
  document.getElementById('frost_opacity').value = op;
  document.getElementById('opacLbl').textContent = op + '%';
  document.getElementById('fps_mode').value = curCfg.fps_mode || 'max';
  document.getElementById('fps').value = curCfg.fps ?? 60;
  document.getElementById('fps').disabled = (curCfg.fps_mode || 'max') === 'max';
  const smBtn = document.getElementById('smoothInterpBtn');
  if (smBtn) {
    const smOn = curCfg.smooth_interpolation !== false;
    smBtn.className = 'chip-toggle ' + (smOn ? 'on' : '');
    smBtn.textContent = smOn ? '✓ 原速 60 帧丝滑补帧' : '原生关键帧 (无补帧)';
  }
  const fsVal = Math.round((curCfg.font_scale ?? 1.0) * 100);
  if (document.getElementById('font_scale')) {
    document.getElementById('font_scale').value = fsVal;
    document.getElementById('fontScaleLbl').textContent = fsVal + '%';
  }
  const fbBtn = document.getElementById('fontBoldBtn');
  if (fbBtn) {
    const fbOn = Boolean(curCfg.font_bold);
    fbBtn.className = 'chip-toggle ' + (fbOn ? 'on' : '');
    fbBtn.textContent = fbOn ? '✓ 全局字体加粗' : '全局字体加粗';
  }
  const auBtn = document.getElementById('autoUpdBtn');
  if (auBtn) {
    const auOn = curCfg.auto_check_updates !== false;
    auBtn.className = 'chip-toggle ' + (auOn ? 'on' : '');
    auBtn.textContent = auOn ? '✓ 自动推送更新' : '手动检查更新';
  }
  document.getElementById('rotation').value = curCfg.rotation || 'auto';
  document.getElementById('carousel_interval_s').value = curCfg.carousel_interval_s || 10;
  document.getElementById('weather_city').value = curCfg.weather_city || '';
  document.getElementById('media_lyrics_offset_ms').value = curCfg.media_lyrics_offset_ms ?? 0;
  const olBtn = document.getElementById('onlineLyricsBtn');
  if (olBtn) {
    const on = curCfg.media_lyrics_online !== false;
    olBtn.className = 'chip-toggle ' + (on ? 'on' : '');
    olBtn.textContent = on ? '✓ 在线匹配同步歌词' : '仅本地 .lrc 歌词';
  }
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
  const bd = curCfg.backdrop || {};
  document.getElementById('bdType').value = bd.type || 'theme';
  document.getElementById('bdStyle').value = bd.style || 'city_window';
  document.getElementById('bdWeather').value = bd.weather_override || 'auto';
  document.getElementById('bdTime').value = bd.time_override || 'auto';
  document.getElementById('bdColor').value = bd.color || '#10141E';
  document.getElementById('bdDim').value = Math.round((bd.dim || 0) * 100);
  renderAssetOptions(bd.asset_path || '');
}

function renderHeaderScenes() {
  const sel = document.getElementById('hdrSceneSel');
  if (!sel) return;
  sel.innerHTML = '';
  curScenes.forEach(sc => {
    const o = document.createElement('option');
    o.value = sc.scene_id;
    o.textContent = sc.name || sc.scene_id;
    if (sc.scene_id === curCfg.active_scene_id) o.selected = true;
    sel.appendChild(o);
  });
  const lbtn = document.getElementById('sceneLockBtn');
  if (lbtn) {
    const locked = Boolean(curCfg.scene_locked);
    lbtn.className = 'chip-toggle ' + (locked ? 'on' : '');
    lbtn.textContent = locked ? '🔒 已锁定当前' : '⚡ 自动切换';
  }
}

async function activateScene(sid) {
  const r = await fetch('/api/scenes/activate', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({scene_id: sid})});
  const d = await r.json();
  if (d.config) applyConfigToLocal(d.config);
}
async function toggleSceneLock() {
  await patchConfig({scene_locked: !curCfg.scene_locked});
  renderHeaderScenes();
}

function renderLayoutView() {
  const isFf = curCfg.layout_mode === 'freeform';
  document.getElementById('modeColBtn').className = 'chip-toggle ' + (!isFf ? 'on' : '');
  document.getElementById('modeFfBtn').className = 'chip-toggle ' + (isFf ? 'on' : '');
  document.getElementById('colPresetBtns').style.display = isFf ? 'none' : 'flex';
  document.getElementById('targetColWrap').style.display = isFf ? 'none' : 'flex';
  document.getElementById('colsBoard').style.display = isFf ? 'none' : 'flex';
  document.getElementById('freeformWrap').style.display = isFf ? 'block' : 'none';
  const topBtn = document.getElementById('topFreeDragBtn');
  if (topBtn) {
    topBtn.className = 'chip-toggle ' + (isFf ? 'on' : '');
    topBtn.textContent = isFf ? '✓ 全元素自由拖拽中 (按住Shift精调)' : '开启全元素鼠标拖拽';
  }
  renderTopPreviewOverlay();
  if (isFf) renderFreeformCanvas(); else renderColsBoard();
}

async function toggleTopFreeDrag() {
  if (curCfg.layout_mode === 'freeform') {
    await setLayoutMode('columns');
  } else if (!curFreeform || !curFreeform.length) {
    await convertToFreeform();
  } else {
    await setLayoutMode('freeform');
  }
}

function renderLayerStage(dom, stageEl) {
  if (!dom || !stageEl) return;
  dom.innerHTML = '';
  const sw = stageEl.clientWidth || 960;
  const sh = stageEl.clientHeight || 231;
  const sx = sw / 1920.0;
  const sy = sh / 462.0;

  curFreeform.forEach((ly, idx) => {
    const meta = widgetCatalog.find(w => w.widget_type === ly.type);
    const box = document.createElement('div');
    box.className = 'ff-layer' + (idx === selLayerIdx ? ' selected' : '');
    box.style.left = Math.round((ly.x || 0) * sx) + 'px';
    box.style.top = Math.round((ly.y || 0) * sy) + 'px';
    box.style.width = Math.round((ly.w || 320) * sx) + 'px';
    box.style.height = Math.round((ly.h || 180) * sy) + 'px';
    box.style.zIndex = String((ly.z || 1) + 2);
    const lblSpan = document.createElement('span');
    lblSpan.textContent = `${ly.label || (meta ? meta.name : ly.type)} · z${ly.z || 1}`;
    const resHandle = document.createElement('div');
    resHandle.className = 'ff-resize';
    box.appendChild(lblSpan);
    box.appendChild(resHandle);

    box.onmousedown = (e) => {
      e.stopPropagation();
      selLayerIdx = idx;
      const isRes = e.target.classList.contains('ff-resize');
      const startX = e.clientX, startY = e.clientY;
      const origX = ly.x || 0, origY = ly.y || 0, origW = ly.w || 320, origH = ly.h || 180;
      const curSw = stageEl.clientWidth || 960, curSh = stageEl.clientHeight || 231;
      const hint = document.getElementById('dragHintLbl');

      function onMove(ev) {
        const dx = (ev.clientX - startX) * (1920.0 / curSw);
        const dy = (ev.clientY - startY) * (462.0 / curSh);
        const snap = v => ev.shiftKey ? Math.round(v) : Math.round(v / 8) * 8;
        if (isRes) {
          ly.w = Math.max(60, Math.min(1920 - origX, snap(origW + dx)));
          ly.h = Math.max(40, Math.min(462 - origY, snap(origH + dy)));
        } else {
          ly.x = Math.max(0, Math.min(1920 - origW, snap(origX + dx)));
          ly.y = Math.max(0, Math.min(462 - origH, snap(origY + dy)));
        }
        box.style.left = Math.round(ly.x * curSw / 1920.0) + 'px';
        box.style.top = Math.round(ly.y * curSh / 462.0) + 'px';
        box.style.width = Math.round(ly.w * curSw / 1920.0) + 'px';
        box.style.height = Math.round(ly.h * curSh / 462.0) + 'px';
        if (hint) hint.textContent = `调整中：X=${ly.x} Y=${ly.y} · W=${ly.w} H=${ly.h}`;
      }
      function onUp() {
        window.removeEventListener('mousemove', onMove);
        window.removeEventListener('mouseup', onUp);
        if (hint) hint.textContent = '提示：开启自由画布后，可直接在上方屏幕预览中鼠标拖拽时钟、宠物和任意卡片的位置与大小';
        renderTopPreviewOverlay();
        renderFreeformCanvas();
        renderInspector();
        saveLayout();
      }
      window.addEventListener('mousemove', onMove);
      window.addEventListener('mouseup', onUp);
    };
    dom.appendChild(box);
  });
}

function renderTopPreviewOverlay() {
  const ov = document.getElementById('topFfOverlay');
  const wrap = document.getElementById('previewWrap');
  if (!ov || !wrap) return;
  const isFf = curCfg.layout_mode === 'freeform';
  ov.className = 'preview-overlay' + (isFf ? ' active' : '');
  if (!isFf) {
    ov.innerHTML = '';
    return;
  }
  renderLayerStage(ov, wrap);
}

(function initStageDrops() {
  ['previewWrap', 'ffStage'].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    el.ondragover = (e) => {
      if (dragPayload && dragPayload.kind === 'new_widget') e.preventDefault();
    };
    el.ondrop = async (e) => {
      if (!dragPayload || dragPayload.kind !== 'new_widget') return;
      e.preventDefault();
      const payload = dragPayload;
      dragPayload = null;
      stopDragAutoScroll();
      const rect = el.getBoundingClientRect();
      const rx = Math.max(0, Math.min(1920, Math.round((e.clientX - rect.left) * (1920.0 / Math.max(1, rect.width)))));
      const ry = Math.max(0, Math.min(462, Math.round((e.clientY - rect.top) * (462.0 / Math.max(1, rect.height)))));
      if (curCfg.layout_mode !== 'freeform') {
        if (id === 'previewWrap') {
          const ci = Math.min(curLayout.length - 1, Math.max(0, Math.floor((rx / 1920.0) * Math.max(1, curLayout.length))));
          addWidgetToCol(ci, payload.type, payload.title);
        }
        return;
      }
      addFreeformLayer(payload.type, payload.title, rx, ry);
    };
  });
})();

async function setLayoutMode(mode) {
  if (mode === 'freeform' && (!curFreeform || !curFreeform.length)) {
    await convertToFreeform();
    return;
  }
  await patchConfig({layout_mode: mode});
  renderLayoutView();
  renderInspector();
}

async function convertToFreeform() {
  const r = await fetch('/api/scenes/convert-freeform', {method:'POST'});
  const d = await r.json();
  if (d.config) {
    applyConfigToLocal(d.config);
    selLayerIdx = 0;
    renderInspector();
  }
}

async function saveBackdrop() {
  const backdrop = {
    type: document.getElementById('bdType').value,
    style: document.getElementById('bdStyle').value,
    weather_override: document.getElementById('bdWeather').value,
    time_override: document.getElementById('bdTime').value,
    color: document.getElementById('bdColor').value,
    asset_path: document.getElementById('bdAsset').value,
    dim: Number(document.getElementById('bdDim').value) / 100.0,
  };
  await patchConfig({backdrop});
}

async function loadAssets() {
  try {
    const r = await fetch('/api/assets');
    const d = await r.json();
    curAssets = d.assets || [];
    renderAssetOptions((curCfg.backdrop || {}).asset_path || '');
  } catch (e) {}
}

function renderAssetOptions(selectedVal) {
  const sel = document.getElementById('bdAsset');
  if (!sel) return;
  sel.innerHTML = '<option value="">(选择素材)</option>';
  curAssets.forEach(a => {
    const o = document.createElement('option');
    o.value = a.filename;
    o.textContent = a.filename;
    if (a.filename === selectedVal) o.selected = true;
    sel.appendChild(o);
  });
}

async function uploadFileBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        const b64 = String(reader.result).split(',')[1];
        const r = await fetch('/api/assets/upload', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({filename: file.name, data_b64: b64})});
        resolve(await r.json());
      } catch (e) { reject(e); }
    };
    reader.readAsDataURL(file);
  });
}

async function uploadBackdropAsset() {
  const inp = document.getElementById('bdUploadFile');
  if (!inp.files.length) return;
  const res = await uploadFileBase64(inp.files[0]);
  if (res.ok) {
    await loadAssets();
    document.getElementById('bdType').value = 'media_file';
    document.getElementById('bdAsset').value = res.filename;
    await saveBackdrop();
  }
}

function renderFreeformCanvas() {
  renderLayerStage(document.getElementById('ffLayersDom'), document.getElementById('ffStage'));
}

async function loadWidgetsAndIcons() {
  const [wr, ir, tr] = await Promise.all([
    fetch('/api/widgets'),
    fetch('/api/widget-icons'),
    fetch('/api/web-widget-templates'),
  ]);
  widgetCatalog = (await wr.json()).widgets || [];
  widgetIcons = (await ir.json()).icons || [];
  webTemplates = (await tr.json()).templates || [];
  renderWidgetLib();
  renderLayoutView();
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
      startDragAutoScroll();
    };
    tile.ondragend = () => { dragPayload = null; stopDragAutoScroll(); };
    tile.onclick = () => {
      if (curCfg.layout_mode === 'freeform') {
        addFreeformLayer(w.widget_type, w.name);
      } else {
        addWidgetToCol(Number(document.getElementById('targetColSel').value || 0), w.widget_type, w.name);
      }
    };
    tile.innerHTML = `<img src="/api/widget-preview/${encodeURIComponent(w.widget_type)}.jpg?theme=${th}" loading="lazy" alt="${w.name}" /><span>${w.name}</span>`;
    lib.appendChild(tile);
  });
}

function addFreeformLayer(wtype, title, dropX, dropY) {
  const maxZ = curFreeform.reduce((m, l) => Math.max(m, l.z || 1), 1);
  const isPet = (wtype === 'pet_companion');
  const w = isPet ? 180 : ((wtype === 'media_stage' || wtype === 'agent_stage') ? 760 : 380);
  const h = isPet ? 180 : ((wtype === 'audio_spectrum' || wtype === 'lyrics_bar' || wtype === 'transit_line_bar') ? 140 : 220);
  const lx = (typeof dropX === 'number') ? Math.max(0, Math.min(1920 - w, Math.round(dropX - w / 2))) : (40 + (curFreeform.length * 24) % 600);
  const ly = (typeof dropY === 'number') ? Math.max(0, Math.min(462 - h, Math.round(dropY - h / 2))) : (40 + (curFreeform.length * 20) % 160);
  curFreeform.push({
    id: 'ly_' + Date.now(),
    type: wtype,
    x: lx,
    y: ly,
    w, h, z: isPet ? 99 : maxZ + 1,
    opacity: isPet ? 0.0 : 1.0,
    borderless: isPet,
    opts: isPet ? {show_card: false, show_name: false} : {},
  });
  selLayerIdx = curFreeform.length - 1;
  renderTopPreviewOverlay();
  renderFreeformCanvas();
  renderInspector();
  saveLayout();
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

function getSelectedMod() {
  if (curCfg.layout_mode === 'freeform') {
    return curFreeform[selLayerIdx] || null;
  }
  const col = curLayout[selLoc.colIdx];
  return col && col.modules ? col.modules[selLoc.modIdx] : null;
}

function renderInspector() {
  const ins = document.getElementById('modInspector');
  const mod = getSelectedMod();
  if (!mod) { ins.className = 'inspector'; ins.innerHTML = ''; return; }
  ins.className = 'inspector open';

  const ffBar = (curCfg.layout_mode === 'freeform') ? `
    <div class="row" style="justify-content:space-between;padding-bottom:8px;margin-bottom:8px;border-bottom:1px solid var(--line);">
      <div class="row">
        <b>图层几何</b>
        <span style="font-size:12px;color:var(--muted);">X</span><input type="number" value="${mod.x||0}" style="width:68px;padding:3px 6px;" onchange="updateSelectedMod({x:Number(this.value)})" />
        <span style="font-size:12px;color:var(--muted);">Y</span><input type="number" value="${mod.y||0}" style="width:68px;padding:3px 6px;" onchange="updateSelectedMod({y:Number(this.value)})" />
        <span style="font-size:12px;color:var(--muted);">W</span><input type="number" value="${mod.w||320}" style="width:68px;padding:3px 6px;" onchange="updateSelectedMod({w:Number(this.value)})" />
        <span style="font-size:12px;color:var(--muted);">H</span><input type="number" value="${mod.h||180}" style="width:68px;padding:3px 6px;" onchange="updateSelectedMod({h:Number(this.value)})" />
        <span style="font-size:12px;color:var(--muted);">透明</span><input type="range" min="0" max="100" value="${Math.round((mod.opacity ?? 1)*100)}" style="width:72px;" onchange="updateSelectedMod({opacity:this.value/100})" />
      </div>
      <div class="row">
        <button class="chip-toggle ${mod.borderless?'on':''}" onclick="updateSelectedMod({borderless:${!mod.borderless}})">无边框</button>
        <button class="btn" onclick="updateSelectedMod({z:(getSelectedMod().z||1)+1})">上移 Z+</button>
        <button class="btn" onclick="updateSelectedMod({z:Math.max(1,(getSelectedMod().z||1)-1)})">下移 Z-</button>
        <button class="btn" onclick="duplicateSelectedLayer()">复制</button>
        <button class="btn" onclick="removeSelectedLayer()">删除</button>
      </div>
    </div>
  ` : '';

  const opts = mod.opts || {};
  const mScaleVal = (opts.font_scale !== undefined && opts.font_scale !== null && opts.font_scale !== '') ? String(opts.font_scale) : 'auto';
  const mBoldVal = (opts.font_bold === true || opts.font_bold === 'true') ? 'true' : ((opts.font_bold === false || opts.font_bold === 'false') ? 'false' : 'auto');
  const typoBar = `
    <div class="row" style="gap:6px;margin-top:8px;padding-top:8px;border-top:1px solid var(--line);">
      <span style="font-size:12px;color:var(--muted);">卡片字体</span>
      <select onchange="updateModOpt('font_scale', this.value)" style="padding:3px 7px;width:auto;font-size:12px;">
        <option value="auto" ${mScaleVal==='auto'?'selected':''}>跟随全局字号</option>
        <option value="0.8" ${mScaleVal==='0.8'?'selected':''}>0.8x 紧凑</option>
        <option value="0.9" ${mScaleVal==='0.9'?'selected':''}>0.9x 略小</option>
        <option value="1.0" ${mScaleVal==='1.0'?'selected':''}>1.0x 标准</option>
        <option value="1.15" ${mScaleVal==='1.15'?'selected':''}>1.15x 清晰</option>
        <option value="1.3" ${mScaleVal==='1.3'?'selected':''}>1.3x 大字</option>
        <option value="1.45" ${mScaleVal==='1.45'?'selected':''}>1.45x 超大</option>
      </select>
      <select onchange="updateModOpt('font_bold', this.value==='auto'?'auto':(this.value==='true'))" style="padding:3px 7px;width:auto;font-size:12px;">
        <option value="auto" ${mBoldVal==='auto'?'selected':''}>跟随全局粗细</option>
        <option value="true" ${mBoldVal==='true'?'selected':''}>卡片加粗</option>
        <option value="false" ${mBoldVal==='false'?'selected':''}>常规细字</option>
      </select>
    </div>
  `;

  if (mod.type === 'agent_stage') {
    const ad = curCfg.agent_display || {};
    const toggles = [
      ['show_brand_icon', '品牌图标'], ['show_agent_name', '智能体名'], ['show_project_name', '项目名'],
      ['show_chat_title', '对话任务'], ['show_status_phrase', '状态短语'], ['show_status_badge', '状态胶囊'],
      ['show_prompt', '动作摘要'], ['show_recent_steps', '最近进度'], ['show_elapsed', '时长'], ['show_step', 'Step'],
    ];
    ins.innerHTML = ffBar + `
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
    ` + typoBar;
    return;
  }

  if (mod.type === 'agent_board') {
    const bd = curCfg.board_display || {};
    const toggles = [
      ['show_agent_badge', '智能体标'], ['show_project', '项目名'], ['show_model', '当前模型'],
      ['show_step', '工作 Step'], ['show_quota_5h', '5小时'], ['show_quota_7d', '本周7天'], ['show_reset_time', '重置时间'],
    ];
    ins.innerHTML = ffBar + `
      <div style="margin-bottom:8px;"><b>Board 显示控制</b></div>
      <div class="row">${toggles.map(([k, lbl]) => `<button class="chip-toggle ${bd[k]!==false?'on':''}" onclick="toggleBoardKey('${k}')">${lbl}</button>`).join('')}</div>
    ` + typoBar;
    return;
  }

  const meta = widgetCatalog.find(w => w.widget_type === mod.type) || {};
  const schema = meta.schema || {supports_icon: true, styles: [], toggles: [], fields: []};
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
    const minAttr = (fextra && fextra.min !== undefined) ? `min="${fextra.min}" max="${fextra.max}" step="any"` : '';
    return `<div class="row" style="gap:4px;"><span style="font-size:12px;color:var(--muted);">${fl}</span><input type="${ftype}" ${minAttr} value="${String(curVal ?? '').replace(/"/g,'&quot;')}" placeholder="${fdef ?? ''}" style="width:110px;padding:4px 7px;" onchange="updateModOpt('${fk}', this.value)" /></div>`;
  }).join('') : '';

  const webHtmlBox = (mod.type === 'web_widget') ? `
    <div style="margin-top:8px;">
      <div class="row" style="justify-content:space-between;margin-bottom:4px;">
        <span style="font-size:12px;color:var(--muted);">自定义 HTML / CSS / JS（自动注入 <code>window.TROFEO_STATE</code>）</span>
        <button class="btn" style="padding:3px 9px;font-size:12px;" onclick="fillHtmlFromTemplate()">载入选中模板代码</button>
      </div>
      <textarea id="webHtmlCode" rows="4" style="width:100%;font-family:Consolas,monospace;font-size:12px;" placeholder="<html>...</html>">${String(opts.html || '').replace(/</g,'&lt;')}</textarea>
      <button class="btn primary" style="margin-top:4px;padding:4px 12px;" onclick="updateModOpt('mode','html');updateModOpt('html', document.getElementById('webHtmlCode').value)">保存并应用 HTML</button>
    </div>
  ` : '';

  const stickerUploadBox = (mod.type === 'image_sticker') ? `
    <div class="row" style="margin-top:8px;">
      <span style="font-size:12px;color:var(--muted);">上传贴纸 (PNG/GIF/WebP)</span>
      <input id="stickerUploadInp" type="file" accept=".png,.webp,.gif,.jpg" onchange="uploadStickerAsset()" style="padding:3px;" />
    </div>
  ` : '';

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

  ins.innerHTML = ffBar + `
    <div class="row" style="justify-content:space-between;">
      ${stylesHtml}
      <div class="row">${petBarHtml}${fieldsHtml}${titleInputHtml}</div>
    </div>
    ${togglesHtml}
    ${typoBar}
    ${webHtmlBox}
    ${stickerUploadBox}
    ${iconPickerHtml}
  `;
}

function fillHtmlFromTemplate() {
  const mod = getSelectedMod();
  if (!mod) return;
  const tplId = (mod.opts && mod.opts.template) || 'neon_clock';
  const tpl = webTemplates.find(t => t.id === tplId) || webTemplates[0];
  if (tpl && document.getElementById('webHtmlCode')) {
    document.getElementById('webHtmlCode').value = tpl.html;
  }
}

async function uploadStickerAsset() {
  const inp = document.getElementById('stickerUploadInp');
  if (!inp || !inp.files.length) return;
  const res = await uploadFileBase64(inp.files[0]);
  if (res.ok) {
    await loadAssets();
    await updateModOpt('asset_path', res.filename);
    renderInspector();
  }
}

function duplicateSelectedLayer() {
  const mod = getSelectedMod();
  if (!mod) return;
  const copy = JSON.parse(JSON.stringify(mod));
  copy.id = 'ly_' + Date.now();
  copy.x = Math.min(1840, (copy.x || 0) + 24);
  copy.y = Math.min(410, (copy.y || 0) + 20);
  copy.z = (copy.z || 1) + 1;
  curFreeform.push(copy);
  selLayerIdx = curFreeform.length - 1;
  renderFreeformCanvas();
  renderInspector();
  saveLayout();
}
function removeSelectedLayer() {
  if (curFreeform.length <= 1) return;
  curFreeform.splice(selLayerIdx, 1);
  selLayerIdx = Math.max(0, selLayerIdx - 1);
  renderFreeformCanvas();
  renderInspector();
  saveLayout();
}

async function toggleModOpt(key, defVal) {
  const mod = getSelectedMod();
  if (!mod) return;
  if (!mod.opts) mod.opts = {};
  const cur = (mod.opts[key] !== undefined) ? Boolean(mod.opts[key]) : Boolean(defVal);
  mod.opts[key] = !cur;
  renderInspector();
  await saveLayout();
}
async function updateModOpt(key, val) {
  const mod = getSelectedMod();
  if (!mod) return;
  if (!mod.opts) mod.opts = {};
  mod.opts[key] = val;
  await saveLayout();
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
  const mod = getSelectedMod();
  if (!mod) return;
  Object.assign(mod, patch);
  renderLayoutView();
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
    applyConfigToLocal(d.config);
    selLoc = {colIdx: 0, modIdx: 0};
    renderColsBoard(); renderInspector();
  }
}
async function saveLayout() {
  if (curCfg.layout_mode === 'freeform') {
    await patchConfig({freeform_layers: curFreeform});
  } else {
    await patchConfig({layout: curLayout});
  }
}

/* Scenes & Rules Tab */
async function loadScenesAndContext() {
  try {
    const [sr, cr] = await Promise.all([fetch('/api/scenes'), fetch('/api/context')]);
    const sd = await sr.json();
    const cd = await cr.json();
    curScenes = sd.scenes || curScenes;
    curRules = sd.scene_rules || curRules;
    renderScenesTab();
    document.getElementById('ctxSceneLbl').textContent = cd.effective_scene_name || cd.effective_scene_id || '—';
    document.getElementById('ctxReasonLbl').textContent = cd.scene_reason || 'manual';
    const ctx = cd.context || {};
    document.getElementById('ctxProcLbl').textContent = (ctx.fg_process || '—') + (ctx.is_fullscreen ? ' [全屏]' : '');
    document.getElementById('ctxIdleLbl').textContent = Math.round(ctx.idle_s || 0) + 's';
    const med = cd.media || {};
    document.getElementById('ctxMediaLbl').textContent = med.is_playing ? (med.title || '播放中') : '未播放';
    document.getElementById('ctxAudioLbl').textContent = cd.audio_backend || 'init';
  } catch (e) {}
}

function renderScenesTab() {
  const grid = document.getElementById('scenesGrid');
  if (grid) {
    grid.innerHTML = '';
    curScenes.forEach((sc, si) => {
      const card = document.createElement('div');
      card.className = 'sc-card' + (sc.scene_id === curCfg.active_scene_id ? ' active' : '');
      card.onclick = (e) => { if (e.target.tagName === 'INPUT' || e.target.tagName === 'BUTTON') return; activateScene(sc.scene_id); };
      card.innerHTML = `
        <div class="row" style="justify-content:space-between;">
          <input value="${sc.name || sc.scene_id}" style="width:130px;font-weight:700;padding:3px 6px;" onchange="curScenes[${si}].name=this.value;saveScenesAndRules()" />
          ${curScenes.length > 1 ? `<button class="btn" style="padding:2px 6px;font-size:11px;" onclick="deleteScene(${si})">✕</button>` : ''}
        </div>
        <div class="row" style="margin-top:8px;font-size:12px;color:var(--muted);justify-content:space-between;">
          <span>${sc.layout_mode==='freeform'?'自由画布':'分栏'} · ${sc.theme}</span>
          <span>FPS <input type="number" min="1" max="60" value="${sc.target_fps||60}" style="width:46px;padding:2px 4px;" onchange="curScenes[${si}].target_fps=Number(this.value);saveScenesAndRules()" /></span>
        </div>`;
      grid.appendChild(card);
    });
  }

  const autoBtn = document.getElementById('autoRuleToggle');
  if (autoBtn) {
    const on = curCfg.auto_scene_enabled !== false;
    autoBtn.className = 'chip-toggle ' + (on ? 'on' : '');
    autoBtn.textContent = on ? '✓ 已开启自动规则' : '已关闭自动规则';
  }
  const ubBtn = document.getElementById('urgentBannerToggle');
  if (ubBtn) {
    const on = curCfg.urgent_banner_enabled !== false;
    ubBtn.className = 'chip-toggle ' + (on ? 'on' : '');
    ubBtn.textContent = on ? '✓ AI紧急事件5秒顶部横幅' : '已关闭顶部横幅';
  }

  const rList = document.getElementById('rulesList');
  if (rList) {
    rList.innerHTML = '';
    const matchTypes = [
      ['process', '前台进程名'], ['title', '窗口标题关键词'], ['fullscreen', '全屏应用/游戏'],
      ['media_playing', '音乐播放中'], ['idle', '键鼠闲置秒数'], ['weather', '天气图标 (rain/snow)'], ['time_range', '时段 (HH:MM-HH:MM)'],
    ];
    curRules.forEach((r, ri) => {
      const row = document.createElement('div');
      row.className = 'rule-row';
      row.innerHTML = `
        <button class="chip-toggle ${r.enabled?'on':''}" onclick="curRules[${ri}].enabled=!curRules[${ri}].enabled;renderScenesTab();saveScenesAndRules()">${r.enabled?'启用':'停用'}</button>
        <input value="${r.name||''}" placeholder="规则名" style="width:140px;" onchange="curRules[${ri}].name=this.value" />
        <select onchange="curRules[${ri}].match_type=this.value">
          ${matchTypes.map(([k, lbl]) => `<option value="${k}" ${r.match_type===k?'selected':''}>${lbl}</option>`).join('')}
        </select>
        <input value="${r.value||''}" placeholder="匹配值 (逗号分隔 / 秒数)" style="flex:1;min-width:140px;" onchange="curRules[${ri}].value=this.value" />
        <span style="font-size:12px;color:var(--muted);">→</span>
        <select onchange="curRules[${ri}].target_scene_id=this.value">
          ${curScenes.map(sc => `<option value="${sc.scene_id}" ${r.target_scene_id===sc.scene_id?'selected':''}>${sc.name||sc.scene_id}</option>`).join('')}
        </select>
        <span style="font-size:12px;color:var(--muted);">防抖s</span>
        <input type="number" min="0" max="30" step="0.5" value="${r.debounce_s ?? 2}" style="width:58px;" onchange="curRules[${ri}].debounce_s=Number(this.value)" />
        <button class="btn" onclick="moveRule(${ri},-1)">↑</button>
        <button class="btn" onclick="moveRule(${ri},1)">↓</button>
        <button class="btn" onclick="curRules.splice(${ri},1);renderScenesTab();saveScenesAndRules()">✕</button>
      `;
      rList.appendChild(row);
    });
  }
}

function createNewScene() {
  const sid = 'scene_' + Date.now();
  curScenes.push({
    scene_id: sid, name: '新自定义场景', theme: curCfg.theme || 'cement_frost',
    layout_mode: 'freeform', layout: JSON.parse(JSON.stringify(curLayout)),
    freeform_layers: [{id: 'ly_' + Date.now(), type: 'clock_date', x: 36, y: 36, w: 380, h: 180, z: 1, opacity: 0.88, borderless: false}],
    backdrop: {type: 'theme', style: 'city_window', weather_override: 'auto', time_override: 'auto', asset_path: '', color: '#10141E', dim: 0},
    frost_blur: 12, frost_opacity: 0.74, pet_enabled: true, pet_id: curCfg.pet_id || 'default_futaba',
    pet_position: 'agent_br', pet_anchor: 'br', pet_scale: 1.0, target_fps: 60,
  });
  saveScenesAndRules().then(() => activateScene(sid));
}
function duplicateActiveScene() {
  const cur = curScenes.find(s => s.scene_id === curCfg.active_scene_id) || curScenes[0];
  if (!cur) return;
  const copy = JSON.parse(JSON.stringify(cur));
  copy.scene_id = 'scene_' + Date.now();
  copy.name = (copy.name || '场景') + ' 副本';
  curScenes.push(copy);
  saveScenesAndRules().then(() => activateScene(copy.scene_id));
}
function deleteScene(idx) {
  if (curScenes.length <= 1) return;
  const removed = curScenes.splice(idx, 1)[0];
  const nextId = (removed.scene_id === curCfg.active_scene_id) ? curScenes[0].scene_id : curCfg.active_scene_id;
  saveScenesAndRules().then(() => activateScene(nextId));
}
function addRule() {
  curRules.push({
    rule_id: 'rule_' + Date.now(), name: '新切换规则', enabled: true,
    match_type: 'process', value: 'notepad.exe', target_scene_id: (curScenes[0] || {}).scene_id || 'default_work', debounce_s: 2.0,
  });
  renderScenesTab();
}
function moveRule(idx, delta) {
  const ni = idx + delta;
  if (ni < 0 || ni >= curRules.length) return;
  const item = curRules.splice(idx, 1)[0];
  curRules.splice(ni, 0, item);
  renderScenesTab();
  saveScenesAndRules();
}
async function toggleAutoScene() {
  await patchConfig({auto_scene_enabled: !(curCfg.auto_scene_enabled !== false)});
  renderScenesTab();
}
async function toggleUrgentBanner() {
  await patchConfig({urgent_banner_enabled: !(curCfg.urgent_banner_enabled !== false)});
  renderScenesTab();
}
async function saveScenesAndRules() {
  const r = await fetch('/api/scenes', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({scenes: curScenes, scene_rules: curRules})});
  const d = await r.json();
  if (d.config) {
    curCfg = d.config;
    renderHeaderScenes();
    renderScenesTab();
  }
}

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

async function toggleOnlineLyrics() {
  await patchConfig({media_lyrics_online: !(curCfg.media_lyrics_online !== false)});
  syncFormFromCfg();
}
async function toggleSmoothInterp() {
  await patchConfig({smooth_interpolation: !(curCfg.smooth_interpolation !== false)});
  syncFormFromCfg();
}
async function toggleGlobalBold() {
  await patchConfig({font_bold: !Boolean(curCfg.font_bold)});
  syncFormFromCfg();
}
async function saveHwCfg() {
  const mode = document.getElementById('fps_mode').value;
  document.getElementById('fps').disabled = (mode === 'max');
  await patchConfig({
    brightness: Number(document.getElementById('brightness').value),
    frost_blur: Number(document.getElementById('frost_blur').value),
    frost_opacity: Number(document.getElementById('frost_opacity').value) / 100.0,
    fps_mode: mode,
    fps: Number(document.getElementById('fps').value || 60),
    font_scale: Number(document.getElementById('font_scale') ? document.getElementById('font_scale').value : 100) / 100.0,
    rotation: document.getElementById('rotation').value,
    carousel_interval_s: Number(document.getElementById('carousel_interval_s').value),
    weather_city: document.getElementById('weather_city').value.trim(),
    media_lyrics_offset_ms: Number(document.getElementById('media_lyrics_offset_ms').value || 0),
  });
}
async function wakeUsbScreen() {
  const btn = document.getElementById('wakeUsbBtn');
  const pr = document.getElementById('probeResult');
  if (btn) { btn.disabled = true; btn.textContent = '唤醒中…'; }
  if (pr) pr.textContent = '正在执行 USB 软件复位唤醒（若首次软复位无效将尝试系统端口重插）…';
  try {
    const r = await fetch('/api/usb/wake', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
    const d = await r.json();
    if (d.ok) {
      if (pr) pr.textContent = `✓ 唤醒成功 (${d.method || 'ok'}): ${d.status_text || ''}`;
      if (btn) { btn.textContent = '✓ 已唤醒'; setTimeout(() => { btn.textContent = '⚡ 唤醒屏幕'; }, 1800); }
      loadState();
    } else {
      if (pr) pr.textContent = `唤醒未成功: ${d.error || '请尝试重插 USB-C 线'}`;
      if (btn) btn.textContent = '⚡ 唤醒屏幕';
    }
  } catch (e) {
    if (pr) pr.textContent = '唤醒请求失败';
    if (btn) btn.textContent = '⚡ 唤醒屏幕';
  } finally {
    if (btn) btn.disabled = false;
  }
}
async function probeHardwareFps() {
  const el = document.getElementById('probeResult');
  el.textContent = '正在实测 USB 屏幕硬件最大帧率...';
  try {
    const r = await fetch('/api/probe-fps', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
    const d = await r.json();
    if (d.ok) {
      el.textContent = `面板 ${d.panel_refresh_hz}Hz · 实测上限 ${d.recommended_max_fps} FPS (推荐 Q${d.recommended_quality})`;
    } else {
      el.textContent = d.error || '探测失败';
    }
  } catch (e) {
    el.textContent = '探测请求失败';
  }
}

async function patchConfig(patch) {
  const r = await fetch('/api/config', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(patch)});
  const d = await r.json();
  if (d.config) {
    curCfg = d.config;
    curScenes = JSON.parse(JSON.stringify(curCfg.scenes || curScenes));
  }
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

let _previewTimer = null;
function refreshPreviewFrame() {
  if (document.visibilityState === 'hidden') {
    _previewTimer = setTimeout(refreshPreviewFrame, 500);
    return;
  }
  const ts = '?t=' + Date.now();
  const pv = document.getElementById('preview');
  const u = document.getElementById('ffUnderlay');
  let settled = false;
  const next = (delayMs) => {
    if (settled) return;
    settled = true;
    _previewTimer = setTimeout(refreshPreviewFrame, delayMs);
  };
  pv.onload = () => next(33);
  pv.onerror = () => next(800);
  pv.src = '/frame.jpg' + ts;
  if (u && curCfg.layout_mode === 'freeform') u.src = '/frame.jpg' + ts;
  setTimeout(() => next(33), 1500);
}
refreshPreviewFrame();
setInterval(() => {
  loadState();
  if (document.getElementById('tabScenes').classList.contains('active')) loadScenesAndContext();
}, 1400);
loadWidgetsAndIcons(); loadState(); loadPets(); loadAssets(); refreshAutostart(); loadAgentsSelect();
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
    on_probe_fps: Optional[Callable[[], dict[str, Any]]] = None,
    on_wake_usb: Optional[Callable[..., dict[str, Any]]] = None,
    on_health: Optional[Callable[[], dict[str, Any]]] = None,
    on_daemon_shutdown: Optional[Callable[[], dict[str, Any]]] = None,
    on_daemon_restart: Optional[Callable[[], dict[str, Any]]] = None,
    media_audio: Optional[Any] = None,
    context_watcher: Optional[Any] = None,
    web_widget_engine: Optional[Any] = None,
    update_service: Optional[Any] = None,
) -> ThreadingHTTPServer:
    """Create and start the background ThreadingHTTPServer."""
    pe = pet_engine or PetEngine()
    theme_preview_cache: dict[str, bytes] = {}
    widget_preview_cache: dict[tuple[str, str], bytes] = {}
    icon_png_cache: dict[str, bytes] = {}
    assets_user_dir = get_app_data_dir() / "assets_user"
    assets_user_dir.mkdir(parents=True, exist_ok=True)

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
            raw = self.rfile.read(min(length, 40_000_000))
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
            elif path == "/stream.mjpg":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store, max-age=0")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                last_seq = -1
                try:
                    while True:
                        t_s = time.perf_counter()
                        last_seq, jpg = frame_buffer.wait_for_jpeg(last_seq, timeout=1.0)
                        if jpg:
                            hdr = (
                                b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                + str(len(jpg)).encode("ascii")
                                + b"\r\n\r\n"
                            )
                            self.wfile.write(hdr + jpg + b"\r\n")
                            self.wfile.flush()
                        dt_s = time.perf_counter() - t_s
                        if dt_s < 0.016:
                            time.sleep(0.016 - dt_s)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return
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
            elif path == "/api/context":
                snap = frame_buffer.get_snapshot_dict()
                ctx_d = context_watcher.get() if context_watcher else snap.get("context", {})
                med_d = media_audio.get() if media_audio else snap.get("media", {})
                if isinstance(med_d, dict):
                    med_d = {k: v for k, v in med_d.items() if k not in ("bars", "peaks")}
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "context": ctx_d,
                        "media": med_d,
                        "effective_scene_id": snap.get("effective_scene_id", config_mgr.get().active_scene_id),
                        "effective_scene_name": snap.get("effective_scene_name", ""),
                        "matched_rule_id": snap.get("matched_rule_id"),
                        "scene_reason": snap.get("scene_reason", "manual"),
                        "audio_backend": (med_d or {}).get("audio_backend", snap.get("audio_backend", "init")),
                    },
                )
            elif path == "/api/scenes":
                cfg = config_mgr.get()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "active_scene_id": cfg.active_scene_id,
                        "auto_scene_enabled": cfg.auto_scene_enabled,
                        "scene_locked": cfg.scene_locked,
                        "scenes": cfg.scenes,
                        "scene_rules": cfg.scene_rules,
                    },
                )
            elif path == "/api/assets":
                files = []
                if assets_user_dir.exists():
                    for fp in sorted(assets_user_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
                        if fp.is_file():
                            files.append({"filename": fp.name, "size": fp.stat().st_size})
                self._send_json(HTTPStatus.OK, {"assets": files})
            elif path == "/api/web-widget-templates":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "templates": [
                            {"id": k, "name": v["name"], "html": v["html"]}
                            for k, v in WEB_WIDGET_TEMPLATES.items()
                        ]
                    },
                )
            elif path.startswith("/api/web-widget-page/"):
                wid = unquote(path[len("/api/web-widget-page/") :])
                sp = web_widget_engine.get_inline_spec(wid) if web_widget_engine else None
                html_out = ""
                if sp:
                    if sp.get("mode") == "html" and sp.get("html"):
                        html_out = str(sp["html"])
                    else:
                        tpl = WEB_WIDGET_TEMPLATES.get(str(sp.get("template") or "neon_clock"))
                        html_out = tpl["html"] if tpl else WEB_WIDGET_TEMPLATES["neon_clock"]["html"]
                else:
                    html_out = WEB_WIDGET_TEMPLATES["neon_clock"]["html"]
                self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", html_out.encode("utf-8"))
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
            elif path == "/api/health":
                h = on_health() if on_health else {"ok": True, "pid": os.getpid(), "heartbeat_age_s": 0.0}
                self._send_json(HTTPStatus.OK, h)
            elif path == "/api/update/status":
                st = update_service.get_status() if update_service else {"has_update": False, "status": "idle"}
                self._send_json(HTTPStatus.OK, {"ok": True, "update": st})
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
                    config_mgr.update({"layout": preset["layout"], "layout_mode": "columns"})
                    if on_config_updated:
                        on_config_updated()
                    self._send_json(HTTPStatus.OK, {"ok": True, "config": config_mgr.to_dict()})
                elif path == "/api/scenes":
                    body = self._read_json()
                    patch_s: dict[str, Any] = {}
                    for k in ("scenes", "scene_rules", "active_scene_id", "auto_scene_enabled", "scene_locked"):
                        if k in body:
                            patch_s[k] = body[k]
                    cfg_new = config_mgr.update(patch_s)
                    if "active_scene_id" in body:
                        cfg_new = config_mgr.activate_scene(str(body["active_scene_id"]))
                    if on_config_updated:
                        on_config_updated()
                    self._send_json(HTTPStatus.OK, {"ok": True, "config": config_mgr.to_dict()})
                elif path == "/api/scenes/activate":
                    body = self._read_json()
                    sid = str(body.get("scene_id") or config_mgr.get().active_scene_id)
                    lock_val = body.get("lock")
                    config_mgr.activate_scene(sid, lock=(bool(lock_val) if lock_val is not None else None))
                    if on_config_updated:
                        on_config_updated()
                    self._send_json(HTTPStatus.OK, {"ok": True, "config": config_mgr.to_dict()})
                elif path == "/api/scenes/convert-freeform":
                    cur_c = config_mgr.get()
                    layers = convert_columns_to_freeform(
                        cur_c.layout,
                        pet_enabled=cur_c.pet_enabled,
                        pet_position=cur_c.pet_position,
                        pet_anchor=cur_c.pet_anchor,
                        pet_scale=cur_c.pet_scale,
                    )
                    config_mgr.update({"layout_mode": "freeform", "freeform_layers": layers})
                    if on_config_updated:
                        on_config_updated()
                    self._send_json(HTTPStatus.OK, {"ok": True, "config": config_mgr.to_dict()})
                elif path == "/api/assets/upload":
                    body = self._read_json()
                    fname_raw = Path(str(body.get("filename") or "asset.png")).name
                    b64 = str(body.get("data_b64") or "")
                    if not b64:
                        raise ValueError("缺少文件内容")
                    raw_bytes = base64.b64decode(b64)
                    safe_name = f"{int(time.time())}_{fname_raw}"
                    dest = assets_user_dir / safe_name
                    dest.write_bytes(raw_bytes)
                    self._send_json(HTTPStatus.OK, {"ok": True, "filename": safe_name, "path": safe_name})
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
                elif path == "/api/probe-fps":
                    if on_probe_fps is None:
                        self._send_json(HTTPStatus.OK, {"ok": False, "error": "当前模式不支持硬件帧率探测"})
                    else:
                        self._send_json(HTTPStatus.OK, on_probe_fps())
                elif path == "/api/usb/wake":
                    if on_wake_usb is None:
                        self._send_json(HTTPStatus.OK, {"ok": False, "error": "当前模式不支持 USB 唤醒"})
                    else:
                        body = self._read_json()
                        allow_os = bool(body.get("allow_os_restart", True))
                        self._send_json(HTTPStatus.OK, on_wake_usb(allow_os_restart=allow_os))
                elif path == "/api/daemon/shutdown":
                    res = on_daemon_shutdown() if on_daemon_shutdown else {"ok": False, "error": "不支持"}
                    self._send_json(HTTPStatus.OK, res)
                elif path == "/api/daemon/restart":
                    res = on_daemon_restart() if on_daemon_restart else {"ok": False, "error": "不支持"}
                    self._send_json(HTTPStatus.OK, res)
                elif path == "/api/update/check":
                    st = update_service.check_now(manual=True) if update_service else {"has_update": False}
                    self._send_json(HTTPStatus.OK, {"ok": True, "update": st})
                elif path == "/api/update/ignore":
                    body = self._read_json()
                    st = update_service.ignore_version(body.get("version")) if update_service else {}
                    self._send_json(HTTPStatus.OK, {"ok": True, "update": st})
                elif path == "/api/update/install":
                    st = update_service.start_install() if update_service else {"status": "error", "error": "Updater unavailable"}
                    self._send_json(HTTPStatus.OK, {"ok": True, "update": st})
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, name="web-server", daemon=True)
    t.start()
    return server
