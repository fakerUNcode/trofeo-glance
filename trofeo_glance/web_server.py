"""Trofeo Glance Studio Web Server, Theme Previews, Pet Importer, and Autostart API."""
from __future__ import annotations

import base64
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import unquote

from PIL import Image

from .agent_registry import AGENT_REGISTRY, resolve_agent_spec
from .collectors import AgentAggregator
from .collectors.custom_store import build_demo_agents
from .config import ConfigManager
from .design_themes import get_design_theme, import_design_md_theme, list_all_themes
from .models import DisplaySnapshot, WeatherInfo
from .pet_engine import PetEngine
from .renderer.canvas import render_frame
from .widgets import WIDGET_CATALOG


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
        daemon_exe = exe.parent / "TrofeoGlanceDaemon.exe"
        if daemon_exe.exists():
            return f'"{daemon_exe}"'
        return f'"{exe}"'
    root = Path(__file__).resolve().parent.parent
    pyw = Path(sys.executable).with_name("pythonw.exe")
    py = pyw if pyw.exists() else Path(sys.executable)
    return f'"{py}" "{root / "run_daemon.py"}"'


def get_autostart_enabled() -> bool:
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
<title>Trofeo Glance Studio · 利民 9.16 设计工坊</title>
<style>
  :root { --bg:#e9eae6; --glass:rgba(255,255,255,0.74); --solid:#ffffff; --border:rgba(255,255,255,0.9); --line:#d8dce2; --ink:#1e2328; --muted:#5f666f; --accent:#1a73e8; --ok:#188038; --warn:#ea580c; }
  * { box-sizing:border-box; font-family:"Microsoft YaHei UI","Segoe UI",sans-serif; }
  body { margin:0; background:radial-gradient(circle at 12% 10%, #dce4ed, transparent 45%), radial-gradient(circle at 88% 85%, #f3f1eb, transparent 50%), var(--bg); color:var(--ink); min-height:100vh; }
  .shell { max-width:1340px; margin:0 auto; padding:18px 22px 28px; }
  header { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:12px; margin-bottom:14px; }
  h1 { margin:0; font-size:20px; font-weight:700; display:flex; align-items:center; gap:10px; }
  .pill { display:inline-flex; align-items:center; gap:8px; padding:7px 14px; border-radius:999px; background:var(--glass); backdrop-filter:blur(14px); border:1px solid var(--border); font-size:12px; color:var(--muted); box-shadow:0 4px 16px rgba(0,0,0,.05); }
  .dot { width:9px; height:9px; border-radius:50%; background:var(--muted); }
  .dot.ok { background:var(--ok); } .dot.warn { background:var(--warn); }
  .glass-card { background:var(--glass); backdrop-filter:blur(16px); border:1px solid var(--border); border-radius:20px; padding:16px; box-shadow:0 8px 28px rgba(30,35,40,.06); margin-bottom:14px; }
  .preview-img { width:100%; height:auto; display:block; border-radius:14px; aspect-ratio:1920/462; object-fit:contain; background:#e4e5e0; box-shadow:inset 0 0 0 1px rgba(0,0,0,.05); }
  .tabs { display:flex; flex-wrap:wrap; gap:8px; margin-bottom:14px; }
  .tab-btn { padding:9px 18px; border-radius:12px; border:1px solid var(--line); background:rgba(255,255,255,0.65); color:var(--muted); font-weight:600; font-size:13px; cursor:pointer; transition:.15s; }
  .tab-btn.active { background:var(--accent); color:#fff; border-color:var(--accent); box-shadow:0 4px 12px rgba(26,115,232,.25); }
  .panel { display:none; } .panel.active { display:block; }
  .grid2 { display:grid; grid-template-columns:repeat(auto-fit,minmax(320px,1fr)); gap:14px; }
  .subcard { background:rgba(255,255,255,0.62); border:1px solid var(--line); border-radius:16px; padding:14px; }
  .subcard h3 { margin:0 0 10px; font-size:14px; }
  label { display:block; font-size:12px; color:var(--muted); margin:9px 0 4px; }
  input, select, button { font-family:inherit; font-size:13px; border-radius:10px; border:1px solid var(--line); padding:8px 11px; background:#fff; color:var(--ink); }
  input[type=range] { padding:0; width:100%; accent-color:var(--accent); }
  .btn { cursor:pointer; font-weight:600; background:#f3f5f8; border:1px solid var(--line); transition:.15s; }
  .btn:hover { border-color:var(--accent); background:#e8f0fe; }
  .btn.primary { background:var(--accent); color:#fff; border-color:var(--accent); }
  .row { display:flex; gap:8px; align-items:center; flex-wrap:wrap; }
  /* Layout Builder */
  .cols-board { display:flex; gap:12px; overflow-x:auto; padding:6px 2px; min-height:190px; }
  .col-box { flex:1; min-width:220px; background:rgba(255,255,255,0.85); border:2px dashed #cfd6e0; border-radius:16px; padding:12px; cursor:grab; transition:.15s; }
  .col-box.drag-over { border-color:var(--accent); background:#eff6ff; }
  .mod-item { display:flex; justify-content:space-between; align-items:center; gap:6px; padding:8px 10px; margin-top:8px; background:#f4f6f9; border:1px solid #e1e5ec; border-radius:10px; font-size:12px; font-weight:600; }
  .widget-lib { display:grid; grid-template-columns:repeat(auto-fill,minmax(185px,1fr)); gap:8px; margin-top:10px; }
  .w-chip { padding:9px 11px; border-radius:12px; background:#fff; border:1px solid var(--line); cursor:pointer; text-align:left; transition:.15s; }
  .w-chip:hover { border-color:var(--accent); transform:translateY(-1px); }
  .w-chip small { display:block; color:var(--muted); font-size:11px; margin-top:2px; }
  /* Themes Gallery */
  .themes-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(290px,1fr)); gap:12px; margin-top:12px; }
  .th-card { background:#fff; border:2px solid var(--line); border-radius:16px; padding:10px; cursor:pointer; transition:.15s; }
  .th-card.active { border-color:var(--accent); box-shadow:0 6px 18px rgba(26,115,232,.18); }
  .th-card img { width:100%; border-radius:10px; aspect-ratio:1920/462; object-fit:cover; display:block; background:#e9eae6; }
  .th-title { font-weight:700; font-size:13px; margin:8px 0 3px; }
  .th-sub { font-size:11px; color:var(--muted); line-height:1.4; }
  .swatches { display:flex; gap:5px; margin-top:7px; }
  .sw { width:14px; height:14px; border-radius:50%; border:1px solid rgba(0,0,0,.1); }
  /* Pet Studio */
  .pet-card { display:inline-flex; flex-direction:column; align-items:center; gap:6px; padding:12px 16px; border-radius:14px; border:2px solid var(--line); background:#fff; cursor:pointer; }
  .pet-card.active { border-color:var(--accent); background:#eff6ff; }
</style>
</head>
<body>
<div class="shell">
  <header>
    <h1>Trofeo Glance Studio · 利民 9.16 纵横视界控制与设计器</h1>
    <div class="row">
      <div class="pill"><span id="usbDot" class="dot"></span><span id="usbText">检测硬件中…</span></div>
      <button class="btn" onclick="stepCarousel(-1)">◀ 上一项</button>
      <button class="btn" onclick="stepCarousel(1)">下一项 ▶</button>
      <button class="btn" id="demoBtn" onclick="toggleDemo()">切换演示数据</button>
    </div>
  </header>

  <div class="glass-card">
    <img id="preview" class="preview-img" src="/frame.jpg" alt="1920x462 Live Preview" />
  </div>

  <div class="tabs">
    <button class="tab-btn active" onclick="openTab('tabLayout', this)">自由拖拽布局 & 24+ 模块</button>
    <button class="tab-btn" onclick="openTab('tabThemes', this)">awesome-design-md 主题预览</button>
    <button class="tab-btn" onclick="openTab('tabPets', this)">桌面宠物 (佐仓双叶 / 导入)</button>
    <button class="tab-btn" onclick="openTab('tabHardware', this)">亮度 · 免软件自启 · 推送</button>
  </div>

  <!-- Tab 1: Layout & 24+ Widgets -->
  <div id="tabLayout" class="panel active glass-card">
    <div class="row" style="justify-content:space-between;margin-bottom:8px;">
      <b>分栏拖动与垂直分割布局（拖动列标题排序，滑动调节分屏比例）</b>
      <div class="row">
        <button class="btn" onclick="addColumn()">+ 新增分栏</button>
        <button class="btn" onclick="resetDefaultLayout()">恢复默认三栏</button>
        <button class="btn primary" onclick="saveLayout()">应用布局到屏幕</button>
      </div>
    </div>
    <div id="colsBoard" class="cols-board"></div>
    <h3 style="margin:14px 0 4px;font-size:14px;">24+ 内置功能信息流模块（点击即可添加到当前选中分栏，最多支持每栏上下 2 个模块）</h3>
    <div class="row" style="margin-bottom:6px;font-size:12px;color:var(--muted);">
      当前目标分栏：<select id="targetColSel" style="width:auto;"></select>
    </div>
    <div id="widgetLib" class="widget-lib"></div>
  </div>

  <!-- Tab 2: VoltAgent/awesome-design-md Theme Gallery -->
  <div id="tabThemes" class="panel glass-card">
    <div class="row" style="justify-content:space-between;">
      <div>
        <b>内置 VoltAgent/awesome-design-md 精选设计主题与实时缩略图</b>
        <div style="font-size:12px;color:var(--muted);margin-top:2px;">水泥白磨砂匹配利民白色喷漆外壳；任务状态字色永远保持独立高对比不变。</div>
      </div>
      <div class="row">
        <input id="mdSlug" placeholder="输入 slug 如 linear.app / raycast" style="width:230px;" />
        <button class="btn primary" onclick="importDesignMd()">在线导入 DESIGN.md</button>
      </div>
    </div>
    <div id="themesGrid" class="themes-grid"></div>
  </div>

  <!-- Tab 3: Pet Studio -->
  <div id="tabPets" class="panel glass-card">
    <div class="grid2">
      <div class="subcard">
        <h3>已加载宠物（默认：佐仓双叶 Futaba Sakura）</h3>
        <div id="petsList" class="row"></div>
        <label>宠物嵌入位置</label>
        <select id="petPos" onchange="savePetCfg()">
          <option value="agent_br">智能体舞台右下角（默认）</option>
          <option value="board_br">Board 看板右下角</option>
          <option value="clock_br">时钟区域右下角</option>
          <option value="dedicated">使用独立宠物模块槽 (pet_companion)</option>
          <option value="hidden">隐藏宠物</option>
        </select>
        <label>宠物缩放比例：<span id="petScaleLbl">1.0x</span></label>
        <input id="petScale" type="range" min="0.5" max="1.6" step="0.1" value="1.0" oninput="document.getElementById('petScaleLbl').textContent=this.value+'x'" onchange="savePetCfg()" />
      </div>
      <div class="subcard">
        <h3>傻瓜式宠物导入（支持 PetDex 链接或本地图片/ZIP）</h3>
        <label>方式 A：粘贴 PetDex 链接一键导入（如 https://petdex.dev/zh/pets/spritesheet-3）</label>
        <div class="row">
          <input id="petUrl" placeholder="https://petdex.dev/zh/pets/..." style="flex:1;" />
          <button class="btn primary" onclick="importPetUrl()">下载导入</button>
        </div>
        <label>方式 B：直接选择本地 .zip / .webp / .gif / .png 文件</label>
        <div class="row">
          <input id="petFile" type="file" accept=".zip,.webp,.gif,.png" style="flex:1;" />
          <button class="btn primary" onclick="uploadPetFile()">上传启用</button>
        </div>
        <div id="petMsg" style="font-size:12px;color:var(--ok);margin-top:8px;"></div>
      </div>
    </div>
  </div>

  <!-- Tab 4: Hardware, Brightness, Autostart & Push -->
  <div id="tabHardware" class="panel glass-card">
    <div class="grid2">
      <div class="subcard">
        <h3>硬件亮度 · 磨砂玻璃 · 免软件关闭后继续生效</h3>
        <label>屏幕亮度：<span id="briLbl">100%</span></label>
        <input id="brightness" type="range" min="15" max="100" step="5" value="100" oninput="document.getElementById('briLbl').textContent=this.value+'%'" onchange="saveHwCfg()" />
        <label>磨砂玻璃模糊度：<span id="blurLbl">12px</span></label>
        <input id="frost_blur" type="range" min="0" max="24" step="2" value="12" oninput="document.getElementById('blurLbl').textContent=this.value+'px'" onchange="saveHwCfg()" />
        <label>玻璃透明度：<span id="opacLbl">74%</span></label>
        <input id="frost_opacity" type="range" min="40" max="95" step="2" value="74" oninput="document.getElementById('opacLbl').textContent=this.value+'%'" onchange="saveHwCfg()" />
        <div class="row" style="margin-top:8px;">
          <div style="flex:1">
            <label>屏幕方向</label>
            <select id="rotation" onchange="saveHwCfg()">
              <option value="auto">自动 (Auto)</option>
              <option value="0">0°</option><option value="180">180°</option>
              <option value="90">90°</option><option value="270">270°</option>
            </select>
          </div>
          <div style="flex:1">
            <label>轮播间隔（秒）</label>
            <input id="carousel_interval_s" type="number" min="3" max="120" value="10" onchange="saveHwCfg()" />
          </div>
        </div>
        <label>天气城市（留空自动调用电脑 GPS 定位）</label>
        <div class="row">
          <input id="weather_city" placeholder="留空使用 Windows GPS" style="flex:1;" />
          <button class="btn primary" onclick="saveHwCfg()">保存</button>
        </div>
        <div style="margin-top:14px;padding:12px;border-radius:12px;background:#eef4ff;border:1px solid #c7dafc;font-size:12px;line-height:1.6;">
          <div class="row" style="justify-content:space-between;">
            <b>关闭软件后继续生效 & 开机静默自启</b>
            <button id="autoStartBtn" class="btn primary" onclick="toggleAutostart()">检测中…</button>
          </div>
          <div style="color:var(--muted);margin-top:6px;">
            注：利民 9.16 硬件固件断帧约 2~3 秒后会回退原厂 Logo。本软件已将渲染与 USB 通信拆分为静默后台守护进程（无需装第三方驱动，直接走 Windows 原生 WinUSB），开启后即使关掉本 GUI 窗口或重启电脑，屏幕依然保持你的最新布局与显示。
          </div>
        </div>
      </div>
      <div class="subcard">
        <h3>外部智能体 / 多项目同步与 InfoPanel 桥接</h3>
        <label>HTTP Image 画面流（供 InfoPanel 或浏览器调用）：</label>
        <input id="bridgeUrl" readonly onclick="this.select()" />
        <label>测试双项目 1:1 分屏 / 多项目滚动推送</label>
        <div class="row" style="margin-top:6px;">
          <select id="pProv" style="flex:1;"></select>
          <select id="pStatus" style="flex:1;">
            <option value="working">进行中 (on it.)</option>
            <option value="needs_approval">等你批准 (your turn.)</option>
            <option value="needs_input">等你回复 (over to you.)</option>
            <option value="error">需要检查 (check.)</option>
            <option value="done">已完成 (all set.)</option>
          </select>
        </div>
        <input id="pProj" placeholder="项目名称（如 payment-service）" value="payment-service" style="margin-top:8px;width:100%;" />
        <input id="pPrompt" placeholder="重要提示词" value="正在完成 Stripe 异步回调幂等校验…" style="margin-top:8px;width:100%;" />
        <div class="row" style="margin-top:10px;">
          <button class="btn primary" onclick="pushTestAgent()">推送测试项目</button>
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
let themesLoaded = false;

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
    document.getElementById('usbText').textContent = s.usb_status_text || '预览模式';
    if (s.config && !curCfg.theme) {
      curCfg = s.config;
      curLayout = JSON.parse(JSON.stringify(curCfg.layout || []));
      syncFormFromCfg();
      renderColsBoard();
    }
    document.getElementById('demoBtn').textContent = (s.demo_mode ? '退出演示模式' : '开启演示模式');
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
  document.getElementById('petScale').value = curCfg.pet_scale || 1.0;
  document.getElementById('petScaleLbl').textContent = (curCfg.pet_scale || 1.0) + 'x';
}

async function loadWidgets() {
  const r = await fetch('/api/widgets');
  const d = await r.json();
  widgetCatalog = d.widgets || [];
  const lib = document.getElementById('widgetLib');
  lib.innerHTML = '';
  widgetCatalog.forEach(w => {
    const b = document.createElement('button');
    b.className = 'w-chip';
    b.innerHTML = `<b>${w.name}</b><small>${w.category} · ${w.description}</small>`;
    b.onclick = () => addWidgetToSelectedCol(w.widget_type, w.name);
    lib.appendChild(b);
  });
}

let dragColIdx = -1;
function renderColsBoard() {
  const board = document.getElementById('colsBoard');
  const sel = document.getElementById('targetColSel');
  const prevSel = sel.value || '0';
  board.innerHTML = '';
  sel.innerHTML = '';
  curLayout.forEach((col, ci) => {
    const opt = document.createElement('option');
    opt.value = String(ci);
    opt.textContent = `第 ${ci + 1} 栏 (${Math.round((col.weight || 0.25)*100)}%)`;
    sel.appendChild(opt);

    const box = document.createElement('div');
    box.className = 'col-box';
    box.draggable = true;
    box.ondragstart = () => { dragColIdx = ci; };
    box.ondragover = (e) => { e.preventDefault(); box.classList.add('drag-over'); };
    box.ondragleave = () => box.classList.remove('drag-over');
    box.ondrop = (e) => {
      e.preventDefault(); box.classList.remove('drag-over');
      if (dragColIdx >= 0 && dragColIdx !== ci) {
        const moved = curLayout.splice(dragColIdx, 1)[0];
        curLayout.splice(ci, 0, moved);
        renderColsBoard();
      }
    };
    const wPct = Math.round((col.weight || 0.25) * 100);
    box.innerHTML = `
      <div class="row" style="justify-content:space-between;">
        <b>:: 第 ${ci + 1} 栏</b>
        <button class="btn" style="padding:2px 8px;font-size:11px;" onclick="removeCol(${ci})">删栏</button>
      </div>
      <label>宽度比例 (${wPct}%)</label>
      <input type="range" min="12" max="70" value="${wPct}" oninput="curLayout[${ci}].weight=this.value/100;this.previousElementSibling.textContent='宽度比例 ('+this.value+'%)'" />
    `;
    (col.modules || []).forEach((m, mi) => {
      const meta = widgetCatalog.find(w => w.widget_type === m.type);
      const item = document.createElement('div');
      item.className = 'mod-item';
      item.innerHTML = `<span>${meta ? meta.name : m.type}</span>
        <span>
          ${mi > 0 ? `<button class="btn" style="padding:2px 6px;" onclick="moveMod(${ci},${mi},-1)">↑</button>` : ''}
          <button class="btn" style="padding:2px 6px;" onclick="removeMod(${ci},${mi})">✕</button>
        </span>`;
      box.appendChild(item);
    });
    board.appendChild(box);
  });
  if (Number(prevSel) < curLayout.length) sel.value = prevSel;
}

function addColumn() {
  if (curLayout.length >= 4) return alert('建议最多分 4 栏以保证清晰阅读');
  curLayout.push({id: 'col_' + Date.now(), weight: 0.25, modules: [{type: 'cpu_monitor'}]});
  renderColsBoard();
}
function removeCol(ci) {
  if (curLayout.length <= 1) return;
  curLayout.splice(ci, 1);
  renderColsBoard();
}
function addWidgetToSelectedCol(wtype, title) {
  const ci = Number(document.getElementById('targetColSel').value || 0);
  const col = curLayout[ci];
  if (!col) return;
  if ((col.modules || []).length >= 2) col.modules.shift();
  col.modules.push({type: wtype, title: title});
  renderColsBoard();
  saveLayout();
}
function moveMod(ci, mi, d) {
  const mods = curLayout[ci].modules;
  const t = mods[mi]; mods[mi] = mods[mi + d]; mods[mi + d] = t;
  renderColsBoard();
}
function removeMod(ci, mi) {
  curLayout[ci].modules.splice(mi, 1);
  renderColsBoard();
}
async function resetDefaultLayout() {
  const r = await fetch('/api/config', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({reset_layout:true})});
  const d = await r.json();
  curCfg = d.config; curLayout = JSON.parse(JSON.stringify(curCfg.layout));
  renderColsBoard();
}
async function saveLayout() {
  await patchConfig({layout: curLayout});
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
      <div class="th-title">${t.name}</div>
      <div class="th-sub">${t.subtitle}</div>
      <div class="swatches">
        <span class="sw" style="background:${t.bg}"></span>
        <span class="sw" style="background:${t.card}"></span>
        <span class="sw" style="background:${t.accent_primary}"></span>
        <span class="sw" style="background:${t.ink_primary}"></span>
      </div>`;
    card.onclick = async () => {
      await patchConfig({theme: t.theme_id});
      document.querySelectorAll('.th-card').forEach(c => c.classList.remove('active'));
      card.classList.add('active');
    };
    grid.appendChild(card);
  });
}

async function importDesignMd() {
  const slug = document.getElementById('mdSlug').value.trim();
  if (!slug) return;
  const r = await fetch('/api/themes/import', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({slug})});
  const d = await r.json();
  if (d.ok) { await patchConfig({theme: d.theme.theme_id}); loadThemes(); }
  else alert(d.error || '导入失败');
}

async function loadPets() {
  const r = await fetch('/api/pets');
  const d = await r.json();
  const list = document.getElementById('petsList');
  list.innerHTML = '';
  (d.pets || []).forEach(p => {
    const c = document.createElement('div');
    c.className = 'pet-card' + ((curCfg.pet_id || 'default_futaba') === p.pet_id ? ' active' : '');
    c.innerHTML = `<img src="${p.preview_url}" style="height:64px;width:auto;" /><b style="font-size:12px;">${p.display_name}</b>`;
    c.onclick = async () => { await patchConfig({pet_id: p.pet_id}); loadPets(); };
    list.appendChild(c);
  });
}
async function savePetCfg() {
  await patchConfig({pet_position: document.getElementById('petPos').value, pet_scale: Number(document.getElementById('petScale').value)});
}
async function importPetUrl() {
  const u = document.getElementById('petUrl').value.trim();
  if (!u) return;
  document.getElementById('petMsg').textContent = '正在下载并解析宠物包…';
  const r = await fetch('/api/pets/import', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({url:u})});
  const d = await r.json();
  if (d.ok) { document.getElementById('petMsg').textContent = '导入成功：' + d.pet.display_name; await patchConfig({pet_id:d.pet.pet_id}); loadPets(); }
  else document.getElementById('petMsg').textContent = d.error || '导入失败';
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
    if (d.ok) { document.getElementById('petMsg').textContent = '已启用：' + d.pet.display_name; await patchConfig({pet_id:d.pet.pet_id}); loadPets(); }
    else document.getElementById('petMsg').textContent = d.error || '导入失败';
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
  const btn = document.getElementById('autoStartBtn');
  btn.textContent = d.enabled ? '✓ 已开启开机自启 (点击关闭)' : '开启开机静默自启';
}
async function toggleAutostart() {
  const r = await fetch('/api/autostart');
  const d = await r.json();
  await fetch('/api/autostart', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({enabled:!d.enabled})});
  refreshAutostart();
}
async function toggleDemo() {
  await patchConfig({demo_mode: !curCfg.demo_mode});
  loadState();
}
async function stepCarousel(delta) {
  await fetch(delta > 0 ? '/api/carousel/next' : '/api/carousel/prev', {method:'POST'});
}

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
      current_step_label: 'Step 12 · 运行中',
      quota: {has_limit:true, quota_5h:79, quota_7d:62, reset_5h:'3h 10m 后重置', reset_7d:'4天 1时 后重置'}
    })
  });
}

setInterval(() => { document.getElementById('preview').src = '/frame.jpg?t=' + Date.now(); }, 700);
setInterval(loadState, 1500);
loadWidgets(); loadState(); loadPets(); refreshAutostart(); loadAgentsSelect();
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
    preview_cache: dict[str, bytes] = {}

    def _render_theme_thumb(theme_id: str) -> bytes:
        if theme_id in preview_cache:
            return preview_cache[theme_id]
        now = time.time()
        demo = build_demo_agents(now=now)[:2]
        wx = WeatherInfo(city="杭州市", temp_c=14.0, temp_min_c=9.0, temp_max_c=17.0, condition_zh="晴间多云", icon_key="partly_cloudy", location_source="gps", updated_at=now)
        snap = DisplaySnapshot(now_ts=now, weather=wx, agents=demo, active_index=0, usb_connected=True)
        img = render_frame(snap, theme_name=theme_id, pet_engine=pe, pet_id="default_futaba", pet_position="agent_br")
        small = img.resize((640, 154), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        small.save(buf, format="JPEG", quality=84)
        data = buf.getvalue()
        preview_cache[theme_id] = data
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
            path = self.path.split("?", 1)[0]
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
            elif path == "/api/widgets":
                self._send_json(
                    HTTPStatus.OK,
                    {"widgets": [w.__dict__ for w in WIDGET_CATALOG]},
                )
            elif path == "/api/themes":
                self._send_json(
                    HTTPStatus.OK,
                    {"themes": [t.to_dict() for t in list_all_themes()]},
                )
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
                if path == "/api/config":
                    patch = self._read_json()
                    if patch.pop("reset_layout", False):
                        from .config import default_layout

                        patch["layout"] = default_layout()
                    updated = config_mgr.update(patch)
                    if on_config_updated:
                        on_config_updated()
                    aggregator.poll_once()
                    self._send_json(HTTPStatus.OK, {"ok": True, "config": config_mgr.to_dict()})
                elif path == "/api/themes/import":
                    body = self._read_json()
                    dt = import_design_md_theme(str(body.get("slug") or body.get("url") or ""))
                    preview_cache.pop(dt.theme_id, None)
                    self._send_json(HTTPStatus.OK, {"ok": True, "theme": dt.to_dict()})
                elif path == "/api/pets/import":
                    body = self._read_json()
                    if body.get("url"):
                        pet = pe.import_from_petdex_url(str(body["url"]))
                    elif body.get("data_b64") and body.get("filename"):
                        raw = base64.b64decode(body["data_b64"])
                        pet = pe.import_pet_bytes(str(body["filename"]), raw, str(body.get("display_name") or ""))
                    else:
                        raise ValueError("缺少 url 或文件数据")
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
