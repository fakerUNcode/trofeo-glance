"""24 built-in modular information-stream widgets & background SystemTelemetry provider."""
from __future__ import annotations

from dataclasses import dataclass
import os
import shutil
import subprocess
import threading
import time
from typing import Any

import psutil


@dataclass(frozen=True)
class WidgetMeta:
    widget_type: str
    name: str
    category: str
    description: str


WIDGET_CATALOG: tuple[WidgetMeta, ...] = (
    WidgetMeta("clock_date", "时钟与日期", "时间与环境", "超大数字时钟、秒数与中文星期日期"),
    WidgetMeta("weather_gps", "GPS 实时天气", "时间与环境", "Windows 原生 GPS 定位与实况气象"),
    WidgetMeta("agent_stage", "智能体双屏舞台", "智能体", "单项目特写 / 2项目 1:1 左右分屏 / 多项目滚动"),
    WidgetMeta("agent_board", "Board 综合看板", "智能体", "额度与真实消耗、当前模型、工作 Step"),
    WidgetMeta("quota_5h", "5小时额度", "智能体", "当前或指定智能体 5h 剩余额度"),
    WidgetMeta("quota_7d", "本周额度", "智能体", "当前或指定智能体本周 7 天剩余额度"),
    WidgetMeta("pet_companion", "桌面宠物独立槽", "智能体", "全尺寸展示佐仓双叶或自定义 PetDex 宠物"),
    WidgetMeta("quota_summary", "双窗口额度总览", "智能体", "同屏对比 Codex 与 Antigravity 5h/周数据"),
    WidgetMeta("git_workspace", "Git 工作区状态", "开发工具", "当前工作目录分支与未提交变更统计"),
    WidgetMeta("cpu_monitor", "CPU 负载曲线", "系统硬件", "处理器占用率、核心频率与历史波形"),
    WidgetMeta("memory_monitor", "内存占用面板", "系统硬件", "已用 / 总物理内存容量与环形条"),
    WidgetMeta("gpu_monitor", "GPU 显卡监控", "系统硬件", "NVIDIA 显存、负载与温度（自动探测）"),
    WidgetMeta("network_speed", "网络实时速率", "系统硬件", "实时上传 / 下载吞吐量（KB/s ~ MB/s）"),
    WidgetMeta("disk_usage", "磁盘空间监测", "系统硬件", "系统盘与当前工作盘剩余容量"),
    WidgetMeta("battery_power", "电池与电源状态", "系统硬件", "电量百分比、充电状态或桌面电源"),
    WidgetMeta("system_uptime", "开机运行时长", "系统硬件", "系统持续运行时间与活跃进程数"),
    WidgetMeta("process_top", "Top 算力进程", "系统硬件", "实时占用 CPU 最高的后台进程"),
    WidgetMeta("pomodoro_timer", "番茄钟专注", "效率工具", "25 分钟专注倒计时与节律进度"),
    WidgetMeta("countdown_target", "目标日倒计时", "效率工具", "距离设定项目里程碑的剩余天数"),
    WidgetMeta("world_clock", "世界时钟对照", "时间与环境", "对比东京 / 伦敦 / 旧金山实时时间"),
    WidgetMeta("media_now_playing", "媒体播放信息", "效率工具", "当前后台媒体播放器/音频活动状态"),
    WidgetMeta("todo_focus", "今日待办焦点", "效率工具", "展示正在推进的关键事项清单"),
    WidgetMeta("daily_quote", "极客短句便签", "效率工具", "简洁设计格言或个人提示"),
    WidgetMeta("custom_text", "自定义文本卡片", "自定义", "显示任意自定义标题与公告正文"),
    WidgetMeta("webhook_feed", "外部 Webhook 信息流", "自定义", "接收外部脚本推送的任意构建/告警信息"),
    WidgetMeta("stock_crypto", "行情关注卡片", "自定义", "展示关注的股票/加密资产备忘看板"),
    WidgetMeta("ambient_visualizer", "声波 / 节律律动", "时间与环境", "随系统负载柔和呼吸的极简律动条"),
    WidgetMeta("media_stage", "黑胶歌词频谱台", "视听氛围", "旋转专辑封面 + 滚动歌词 + WASAPI 实时频谱"),
    WidgetMeta("media_vinyl", "旋转黑胶唱片", "视听氛围", "SMTC 实时专辑封面黑胶唱盘与歌名进度"),
    WidgetMeta("audio_spectrum", "实时音频频谱", "视听氛围", "48段 WASAPI Loopback FFT 柱状/镜像/声波"),
    WidgetMeta("lyrics_bar", "滚动歌词条", "视听氛围", "自动匹配本地 .lrc 与公开同步歌词"),
    WidgetMeta("living_window", "天气昼夜全景窗", "视听氛围", "随本地天气与时段自动变化的窗景生态"),
    WidgetMeta("split_flap_board", "机场机械翻牌屏", "视听氛围", "复古机械翻牌字符显示时间/天气/状态"),
    WidgetMeta("transit_line_bar", "电车报站进度条", "视听氛围", "山手线风格横向站点轨展示任务与步骤"),
    WidgetMeta("web_widget", "HTML/Web 插件槽", "自由扩展", "运行自定义 HTML/CSS/JS 或网页卡片并注入实时状态"),
    WidgetMeta("image_sticker", "透明贴纸 / 动图", "自由扩展", "叠加自定义 PNG 边框/贴纸或动态 GIF/WebP"),
)

WIDGET_TYPES = {w.widget_type for w in WIDGET_CATALOG}

_PROVIDERS_CHOICES = [
    ("auto", "跟随当前"),
    ("codex", "Codex"),
    ("antigravity", "Antigravity"),
    ("claude", "Claude Code"),
    ("gemini", "Gemini CLI"),
    ("kiro", "Kiro"),
    ("cursor", "Cursor"),
]

# Per-widget custom options schema: ONLY controls that genuinely render for each widget!
WIDGET_SCHEMAS: dict[str, dict[str, Any]] = {
    "clock_date": {
        "supports_icon": False,
        "styles": [("standard", "标准"), ("centered", "居中"), ("minimal", "极简")],
        "toggles": [
            ("show_seconds", "秒数", True),
            ("show_date", "日期", True),
            ("show_weekday", "星期", True),
            ("show_usb_dot", "连接点", True),
            ("format_12h", "12小时制", False),
        ],
        "fields": [],
    },
    "weather_gps": {
        "supports_icon": False,
        "styles": [("standard", "标准"), ("compact", "紧凑"), ("minimal", "纯温度")],
        "toggles": [
            ("show_weather_icon", "天气图标", True),
            ("show_condition", "天气文字", True),
            ("show_city", "城市名", True),
            ("show_gps_pin", "定位图标", True),
            ("show_minmax", "高低温", True),
        ],
        "fields": [],
    },
    "quota_5h": {
        "supports_icon": True,
        "styles": [("bar", "条形"), ("ring", "圆环"), ("sparkline", "折线"), ("minimal", "极简")],
        "toggles": [
            ("show_icon", "图标", True),
            ("show_title", "标题", True),
            ("show_agent_tag", "智能体名", True),
            ("show_reset_time", "重置时间", True),
        ],
        "fields": [
            ("provider", "来源", "select", "auto", _PROVIDERS_CHOICES),
            ("manual_pct", "校准%", "number", "", {"min": 0, "max": 100}),
        ],
    },
    "quota_7d": {
        "supports_icon": True,
        "styles": [("bar", "条形"), ("ring", "圆环"), ("sparkline", "折线"), ("minimal", "极简")],
        "toggles": [
            ("show_icon", "图标", True),
            ("show_title", "标题", True),
            ("show_agent_tag", "智能体名", True),
            ("show_reset_time", "重置时间", True),
        ],
        "fields": [
            ("provider", "来源", "select", "auto", _PROVIDERS_CHOICES),
            ("manual_pct", "校准%", "number", "", {"min": 0, "max": 100}),
        ],
    },
    "cpu_monitor": {
        "supports_icon": True,
        "styles": [("bar", "条形"), ("ring", "圆环"), ("sparkline", "折线"), ("minimal", "极简")],
        "toggles": [("show_icon", "图标", True), ("show_title", "标题", True), ("show_sub", "主频", True)],
        "fields": [],
    },
    "memory_monitor": {
        "supports_icon": True,
        "styles": [("bar", "条形"), ("ring", "圆环"), ("sparkline", "折线"), ("minimal", "极简")],
        "toggles": [("show_icon", "图标", True), ("show_title", "标题", True), ("show_sub", "容量", True)],
        "fields": [],
    },
    "gpu_monitor": {
        "supports_icon": True,
        "styles": [("bar", "条形"), ("ring", "圆环"), ("sparkline", "折线"), ("minimal", "极简")],
        "toggles": [("show_icon", "图标", True), ("show_title", "标题", True), ("show_sub", "温度", True)],
        "fields": [],
    },
    "disk_usage": {
        "supports_icon": True,
        "styles": [("bar", "条形"), ("ring", "圆环"), ("minimal", "极简")],
        "toggles": [("show_icon", "图标", True), ("show_title", "标题", True), ("show_sub", "剩余容量", True)],
        "fields": [],
    },
    "battery_power": {
        "supports_icon": True,
        "styles": [("bar", "条形"), ("ring", "圆环"), ("minimal", "极简")],
        "toggles": [("show_icon", "图标", True), ("show_title", "标题", True), ("show_sub", "供电方式", True)],
        "fields": [],
    },
    "network_speed": {
        "supports_icon": True,
        "styles": [("standard", "双行"), ("sparkline", "折线"), ("minimal", "精简")],
        "toggles": [
            ("show_icon", "图标", True),
            ("show_title", "标题", True),
            ("show_download", "下载", True),
            ("show_upload", "上传", True),
        ],
        "fields": [],
    },
    "pomodoro_timer": {
        "supports_icon": True,
        "styles": [("bar", "条形"), ("ring", "圆环"), ("minimal", "极简")],
        "toggles": [("show_icon", "图标", True), ("show_title", "标题", True)],
        "fields": [("minutes", "分钟", "number", 25, {"min": 1, "max": 120})],
    },
    "countdown_target": {
        "supports_icon": True,
        "styles": [("standard", "标准"), ("minimal", "极简")],
        "toggles": [("show_icon", "图标", True), ("show_title", "标题", True), ("show_target_name", "目标名", True)],
        "fields": [("target_name", "目标", "text", "Release", {}), ("target_date", "日期", "text", "2026-12-31", {})],
    },
    "world_clock": {
        "supports_icon": True,
        "styles": [("standard", "标准"), ("minimal", "极简")],
        "toggles": [("show_icon", "图标", True), ("show_title", "标题", True), ("show_city", "城市", True)],
        "fields": [("city", "城市", "text", "Tokyo", {}), ("tz_offset", "UTC+", "number", 9, {"min": -12, "max": 14})],
    },
    "git_workspace": {
        "supports_icon": True,
        "styles": [("standard", "标准"), ("minimal", "极简")],
        "toggles": [("show_icon", "图标", True), ("show_title", "标题", True), ("show_dirty", "变更数", True)],
        "fields": [],
    },
    "system_uptime": {
        "supports_icon": True,
        "styles": [("standard", "标准"), ("minimal", "极简")],
        "toggles": [("show_icon", "图标", True), ("show_title", "标题", True), ("show_procs", "进程数", True)],
        "fields": [],
    },
    "pet_companion": {
        "supports_icon": False,
        "styles": [],
        "toggles": [("show_name", "名称", True)],
        "fields": [],
    },
    "media_stage": {
        "supports_icon": True,
        "styles": [("standard", "黑胶三栏"), ("compact", "紧凑频谱"), ("minimal", "极简歌词")],
        "toggles": [("show_cover", "黑胶封面", True), ("show_lyrics", "歌词", True), ("show_spectrum", "频谱", True), ("show_progress", "进度条", True)],
        "fields": [],
    },
    "media_vinyl": {
        "supports_icon": False,
        "styles": [("disc", "黑胶唱盘"), ("cover", "方形封面")],
        "toggles": [("show_title", "歌名", True), ("show_artist", "歌手", True), ("show_progress", "进度", True)],
        "fields": [],
    },
    "audio_spectrum": {
        "supports_icon": True,
        "styles": [("bars", "柱状"), ("mirror", "镜像"), ("wave", "声波"), ("particles", "粒子")],
        "toggles": [("show_icon", "图标", False), ("show_title", "标题", False), ("show_peaks", "峰值帽", True), ("rainbow", "彩虹渐变", True)],
        "fields": [("sensitivity", "灵敏度", "number", 1.0, {"min": 0.4, "max": 3.0})],
    },
    "lyrics_bar": {
        "supports_icon": True,
        "styles": [("dual_line", "双行滚动"), ("hero_single", "大字单行"), ("karaoke", "卡拉OK扫色")],
        "toggles": [("show_icon", "图标", False), ("show_title", "歌名", True)],
        "fields": [],
    },
    "living_window": {
        "supports_icon": False,
        "styles": [("city_window", "都市窗台"), ("japanese_eaves", "日式屋檐"), ("mountain_sea", "山海远景")],
        "toggles": [("show_badge", "气象标", True), ("show_pet", "联动桌宠", True)],
        "fields": [
            ("weather_override", "天气", "select", "auto", [("auto", "实况天气"), ("sun", "晴天"), ("cloudy", "多云"), ("rain", "小雨"), ("storm", "雷雨"), ("snow", "飘雪"), ("fog", "薄雾")]),
            ("time_override", "时段", "select", "auto", [("auto", "实时昼夜"), ("dawn", "清晨"), ("day", "白昼"), ("sunset", "傍晚"), ("night", "深夜")]),
        ],
    },
    "split_flap_board": {
        "supports_icon": True,
        "styles": [("departure", "航显信息"), ("clock_hero", "大字翻牌"), ("custom", "自定义文本")],
        "toggles": [("show_icon", "图标", True), ("show_title", "标题", True)],
        "fields": [("text", "文本", "text", "TROFEO 9.16 · ON TIME", {})],
    },
    "transit_line_bar": {
        "supports_icon": True,
        "styles": [("yamanote", "山手线绿"), ("shinkansen", "新干线蓝"), ("night_exp", "夜行金")],
        "toggles": [("show_icon", "图标", True), ("show_title", "线路名", True)],
        "fields": [
            ("data_source", "站点源", "select", "auto", [("auto", "智能体进度"), ("todo", "今日待办"), ("pomodoro", "番茄钟")]),
        ],
    },
    "web_widget": {
        "supports_icon": False,
        "styles": [("standard", "全尺寸")],
        "toggles": [("transparent_bg", "透明背景", False)],
        "fields": [
            ("mode", "模式", "select", "template", [("template", "内置模板"), ("html", "自定义HTML"), ("url", "网页URL")]),
            ("template", "模板", "select", "neon_clock", [("neon_clock", "赛博时钟"), ("starfield_3d", "3D星海"), ("system_hud", "科幻HUD"), ("github_pulse", "代码脉冲")]),
            ("url", "URL", "text", "", {}),
            ("refresh_ms", "刷新ms", "number", 500, {"min": 200, "max": 10000}),
        ],
    },
    "image_sticker": {
        "supports_icon": False,
        "styles": [("contain", "完整适配"), ("cover", "铺满裁切")],
        "toggles": [("show_card", "毛玻璃底", False)],
        "fields": [("asset_path", "文件名", "text", "", {})],
    },
}


def get_widget_schema(widget_type: str) -> dict[str, Any]:
    if widget_type in WIDGET_SCHEMAS:
        return WIDGET_SCHEMAS[widget_type]
    if widget_type in ("custom_text", "daily_quote", "stock_crypto"):
        return {
            "supports_icon": True,
            "styles": [("standard", "标准"), ("minimal", "极简")],
            "toggles": [("show_icon", "图标", True), ("show_title", "标题", True)],
            "fields": [("text", "内容", "text", "", {})],
        }
    return {
        "supports_icon": True,
        "styles": [("standard", "标准"), ("minimal", "极简")],
        "toggles": [("show_icon", "图标", True), ("show_title", "标题", True)],
        "fields": [],
    }


class SystemTelemetry:
    """Non-blocking background system telemetry collector using psutil & optional nvidia-smi."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cpu_history: list[float] = [0.0] * 18
        self._last_net = psutil.net_io_counters()
        self._last_net_ts = time.time()
        self._data: dict[str, Any] = {
            "cpu_pct": 0.0,
            "cpu_freq_ghz": 0.0,
            "cpu_cores": psutil.cpu_count(logical=True) or 1,
            "cpu_history": list(self._cpu_history),
            "mem_pct": 0.0,
            "mem_used_gb": 0.0,
            "mem_total_gb": 0.0,
            "disk_pct": 0.0,
            "disk_free_gb": 0.0,
            "disk_total_gb": 0.0,
            "net_up_kbps": 0.0,
            "net_down_kbps": 0.0,
            "battery_pct": None,
            "battery_plugged": True,
            "uptime_s": 0.0,
            "proc_count": 0,
            "top_proc": "",
            "gpu_name": "集成 / 通用显示",
            "gpu_util": None,
            "gpu_mem_pct": None,
            "gpu_temp": None,
            "git_branch": "",
            "git_dirty": 0,
        }
        self._slow_tick = 0

    def start(self) -> None:
        self.sample_once()
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="sys-telemetry", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.sample_once()
            except Exception:
                pass
            self._stop.wait(1.5)

    def sample_once(self) -> dict[str, Any]:
        now = time.time()
        cpu = psutil.cpu_percent(interval=None)
        freq = psutil.cpu_freq()
        vm = psutil.virtual_memory()
        drive = os.path.splitdrive(os.getcwd())[0] + "\\" if os.name == "nt" else "/"
        du = shutil.disk_usage(drive)

        net = psutil.net_io_counters()
        dt = max(0.2, now - self._last_net_ts)
        up_kbps = max(0.0, (net.bytes_sent - self._last_net.bytes_sent) / dt / 1024.0)
        dn_kbps = max(0.0, (net.bytes_recv - self._last_net.bytes_recv) / dt / 1024.0)
        self._last_net = net
        self._last_net_ts = now

        bat = None
        try:
            bat = psutil.sensors_battery()
        except Exception:
            bat = None

        uptime_s = max(0.0, now - psutil.boot_time())

        # Run heavier checks every ~6 seconds
        gpu_info: dict[str, Any] = {}
        git_info: dict[str, Any] = {}
        top_proc = ""
        if self._slow_tick % 4 == 0:
            gpu_info = self._probe_gpu()
            git_info = self._probe_git()
            try:
                procs = sorted(
                    psutil.process_iter(["name", "cpu_percent"]),
                    key=lambda p: p.info.get("cpu_percent") or 0.0,
                    reverse=True,
                )
                for p in procs[:5]:
                    nm = str(p.info.get("name") or "")
                    if nm and "idle" not in nm.lower():
                        top_proc = f"{nm} ({p.info.get('cpu_percent', 0):.0f}%)"
                        break
            except Exception:
                pass
        self._slow_tick += 1

        with self._lock:
            self._cpu_history = (self._cpu_history + [float(cpu)])[-18:]
            self._data.update(
                {
                    "cpu_pct": float(cpu),
                    "cpu_freq_ghz": round((freq.current / 1000.0), 2) if freq else 0.0,
                    "cpu_history": list(self._cpu_history),
                    "mem_pct": float(vm.percent),
                    "mem_used_gb": round(vm.used / (1024**3), 1),
                    "mem_total_gb": round(vm.total / (1024**3), 1),
                    "disk_pct": round((du.used / max(1, du.total)) * 100.0, 1),
                    "disk_free_gb": round(du.free / (1024**3), 1),
                    "disk_total_gb": round(du.total / (1024**3), 1),
                    "net_up_kbps": round(up_kbps, 1),
                    "net_down_kbps": round(dn_kbps, 1),
                    "battery_pct": round(bat.percent, 0) if bat else None,
                    "battery_plugged": bool(bat.power_plugged) if bat else True,
                    "uptime_s": uptime_s,
                    "proc_count": len(psutil.pids()),
                }
            )
            if top_proc:
                self._data["top_proc"] = top_proc
            if gpu_info:
                self._data.update(gpu_info)
            if git_info:
                self._data.update(git_info)
            return dict(self._data)

    def get(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._data)

    def _probe_gpu(self) -> dict[str, Any]:
        try:
            out = subprocess.check_output(
                [
                    "nvidia-smi",
                    "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                    "--format=csv,noheader,nounits",
                ],
                text=True,
                creationflags=0x08000000 if os.name == "nt" else 0,
                timeout=1.5,
            ).strip()
            if out:
                parts = [p.strip() for p in out.splitlines()[0].split(",")]
                if len(parts) >= 5:
                    mem_u = float(parts[2])
                    mem_t = max(1.0, float(parts[3]))
                    return {
                        "gpu_name": parts[0][:22],
                        "gpu_util": float(parts[1]),
                        "gpu_mem_pct": round((mem_u / mem_t) * 100.0, 1),
                        "gpu_temp": float(parts[4]),
                    }
        except Exception:
            pass
        return {}

    def _probe_git(self) -> dict[str, Any]:
        try:
            br = subprocess.check_output(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                text=True,
                stderr=subprocess.DEVNULL,
                creationflags=0x08000000 if os.name == "nt" else 0,
                timeout=1.0,
            ).strip()
            st = subprocess.check_output(
                ["git", "status", "--porcelain"],
                text=True,
                stderr=subprocess.DEVNULL,
                creationflags=0x08000000 if os.name == "nt" else 0,
                timeout=1.0,
            )
            return {"git_branch": br, "git_dirty": len([x for x in st.splitlines() if x.strip()])}
        except Exception:
            return {}
