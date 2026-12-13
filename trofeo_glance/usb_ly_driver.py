"""Native Windows WinUSB driver for Thermalright Trofeo Vision 9.16 LCD (0416:5408 / 0416:5409).

Implements the verified LY chunked USB bulk protocol directly over Windows
winusb.dll + setupapi.dll without requiring libusb or Zadig re-flashing.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import io
import logging
import os
from pathlib import Path
import struct
import subprocess
import sys
import time
from typing import Any, Optional

from PIL import Image, ImageEnhance

log = logging.getLogger(__name__)

VID_THERMALRIGHT = 0x0416
PID_LY = 0x5408
PID_LY1 = 0x5409

PANEL_WIDTH = 1920
PANEL_HEIGHT = 462
PANEL_REFRESH_HZ = 60
MAX_ADAPTIVE_FPS = 60
MAX_JPEG_BYTES = 440_000  # Strictly below 450,000-byte firmware drop ceiling

_HANDSHAKE_HEADER = bytes([
    0x02, 0xFF, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
])
_HANDSHAKE_PACKET = _HANDSHAKE_HEADER + bytes(2032)
_HANDSHAKE_READ_SIZE = 512

_CHUNK_SIZE = 512
_CHUNK_HEADER_SIZE = 16
_CHUNK_DATA_SIZE = 496
_USB_WRITE_SIZE = 4096

_DEFAULT_GUIDS = (
    "{3876E417-E089-4BCC-BBF8-47ABA55E46FB}",
    "{A5DCBF10-6530-11D2-901F-00C04FB951ED}",
)


@dataclass(frozen=True)
class HandshakeInfo:
    """Decoded handshake metadata from a Trofeo Vision LY panel."""

    pid: int
    pm: int
    sub: int
    auto_rotation: int
    width: int = PANEL_WIDTH
    height: int = PANEL_HEIGHT


def build_handshake_packet() -> bytes:
    """Return the exact 2048-byte LY initialization packet."""
    return _HANDSHAKE_PACKET


def parse_handshake_reply(resp: bytes, pid: int = PID_LY) -> HandshakeInfo:
    """Validate and decode the 512-byte handshake response from LY/LY1 panels."""
    if len(resp) < 37 or resp[0] != 0x03 or resp[1] != 0xFF or resp[8] != 0x01:
        head = resp[:16].hex(" ") if resp else "<empty>"
        raise ValueError(f"Invalid LY handshake reply (len={len(resp)}, head={head})")

    raw_sub = resp[22] if len(resp) > 22 else 0
    if pid == PID_LY:
        raw_pm = resp[20]
        if raw_pm <= 3:
            raw_pm = 1
        pm = 64 + raw_pm
        sub = raw_sub + 1
    else:
        pm = 49 + resp[20]
        sub = raw_sub

    auto_rotation = 0 if sub in (2, 3, 4) else 180
    return HandshakeInfo(pid=pid, pm=pm, sub=sub, auto_rotation=auto_rotation)


def build_ly_frame_chunks(payload: bytes, pid: int = PID_LY) -> bytes:
    """Wrap JPEG bytes into 512-byte LY protocol chunks (padded to mult-of-4 on 0x5408)."""
    total_size = len(payload)
    num_chunks = total_size // _CHUNK_DATA_SIZE + 1
    last_chunk_data = total_size % _CHUNK_DATA_SIZE
    cmd = 1 if pid == PID_LY else 2

    buf = bytearray(num_chunks * _CHUNK_SIZE)
    for i in range(num_chunks):
        offset = i * _CHUNK_SIZE
        data_len = last_chunk_data if i == num_chunks - 1 else _CHUNK_DATA_SIZE
        buf[offset] = 0x01
        buf[offset + 1] = 0xFF
        struct.pack_into("<I", buf, offset + 2, total_size)
        struct.pack_into("<H", buf, offset + 6, data_len)
        buf[offset + 8] = cmd
        struct.pack_into("<H", buf, offset + 9, num_chunks)
        struct.pack_into("<H", buf, offset + 11, i)
        src = i * _CHUNK_DATA_SIZE
        if data_len > 0:
            buf[offset + _CHUNK_HEADER_SIZE : offset + _CHUNK_HEADER_SIZE + data_len] = payload[
                src : src + data_len
            ]

    pad_mult = 4 if pid == PID_LY else 1
    rem = num_chunks % pad_mult
    if rem != 0:
        padded_chunks = num_chunks + (pad_mult - rem)
        return bytes(buf) + bytes((padded_chunks - num_chunks) * _CHUNK_SIZE)
    return bytes(buf)


def encode_jpeg_for_ly(
    img: Image.Image,
    rotation_deg: int = 0,
    max_bytes: int = MAX_JPEG_BYTES,
    brightness_pct: int = 100,
    start_quality: int = 92,
) -> bytes:
    """Apply optional panel brightness scaling, rotate, and encode baseline 4:2:0 JPEG."""
    work = img if img.mode == "RGB" else img.convert("RGB")
    if brightness_pct < 100:
        factor = max(0.10, min(1.0, brightness_pct / 100.0))
        work = ImageEnhance.Brightness(work).enhance(factor)
    rot = rotation_deg % 360
    if rot == 90:
        work = work.transpose(Image.Transpose.ROTATE_270)
    elif rot == 180:
        work = work.transpose(Image.Transpose.ROTATE_180)
    elif rot == 270:
        work = work.transpose(Image.Transpose.ROTATE_90)

    q_steps = tuple(q for q in (92, 86, 82, 76, 68, 60, 50, 42) if q <= start_quality) or (42,)
    data = b""
    for quality in q_steps:
        out = io.BytesIO()
        work.save(
            out,
            format="JPEG",
            quality=quality,
            subsampling=2,
            progressive=False,
            optimize=False,
        )
        data = out.getvalue()
        if len(data) <= max_bytes:
            return data
    return data


def _build_probe_sample_image() -> Image.Image:
    """Create a realistic 1920x462 test frame for hardware USB throughput probing."""
    from PIL import ImageDraw

    im = Image.new("RGB", (PANEL_WIDTH, PANEL_HEIGHT), (22, 28, 42))
    d = ImageDraw.Draw(im)
    for x in range(0, PANEL_WIDTH, 160):
        d.rounded_rectangle([x + 12, 24, x + 148, PANEL_HEIGHT - 24], radius=16, fill=(36, 48, 72), outline=(88, 130, 210), width=2)
        d.ellipse([x + 36, 64, x + 124, 152], fill=(56, 189, 248))
    return im


def _resolve_rotation_deg(handshake_info: Optional[HandshakeInfo], rotation_cfg: str) -> int:
    if rotation_cfg == "auto":
        return handshake_info.auto_rotation if handshake_info else 180
    try:
        return int(rotation_cfg) % 360
    except ValueError:
        return 0


class _UsbTelemetryMixin:
    """Shared real-time USB throughput telemetry and hardware max-FPS probing."""

    handshake_info: Optional[HandshakeInfo]
    connected: bool

    def _init_telemetry(self) -> None:
        self.panel_refresh_hz: int = PANEL_REFRESH_HZ
        self.last_send_ms: float = 0.0
        self.avg_send_ms: float = 0.0
        self.last_write_ms: float = 0.0
        self.last_ack_ms: float = 0.0
        self.avg_write_ms: float = 0.0
        self.avg_ack_ms: float = 0.0
        self.last_jpeg_kb: float = 0.0
        self.measured_usb_fps: float = 0.0

    def _reset_telemetry(self) -> None:
        self.last_send_ms = 0.0
        self.avg_send_ms = 0.0
        self.last_write_ms = 0.0
        self.last_ack_ms = 0.0
        self.avg_write_ms = 0.0
        self.avg_ack_ms = 0.0
        self.last_jpeg_kb = 0.0
        self.measured_usb_fps = 0.0

    def _record_send_sample(
        self,
        elapsed_ms: float,
        jpeg_len: int,
        write_ms: float = 0.0,
        ack_ms: float = 0.0,
    ) -> None:
        ms = max(0.2, float(elapsed_ms))
        self.last_send_ms = ms
        self.avg_send_ms = ms if self.avg_send_ms <= 0.0 else (self.avg_send_ms * 0.75 + ms * 0.25)
        w_ms = max(0.0, float(write_ms))
        a_ms = max(0.0, float(ack_ms))
        self.last_write_ms = w_ms
        self.last_ack_ms = a_ms
        self.avg_write_ms = w_ms if self.avg_write_ms <= 0.0 else (self.avg_write_ms * 0.75 + w_ms * 0.25)
        self.avg_ack_ms = a_ms if self.avg_ack_ms <= 0.0 else (self.avg_ack_ms * 0.75 + a_ms * 0.25)
        self.last_jpeg_kb = jpeg_len / 1024.0
        self.measured_usb_fps = min(float(self.panel_refresh_hz), 1000.0 / max(1.0, self.avg_send_ms))

    def probe_max_fps(
        self,
        sample_img: Optional[Image.Image] = None,
        rotation_cfg: str = "auto",
        brightness_pct: int = 100,
        frames: int = 10,
        qualities: tuple[int, ...] = (92, 84, 76),
    ) -> dict[str, Any]:
        """Measure actual USB bulk + firmware decode throughput across JPEG qualities."""
        if not self.connected:
            return {"ok": False, "error": "USB 屏幕未连接", "panel_refresh_hz": self.panel_refresh_hz}

        base_img = sample_img if sample_img is not None else _build_probe_sample_image()
        rot = _resolve_rotation_deg(self.handshake_info, rotation_cfg)
        n_frames = max(3, min(30, int(frames)))
        results: list[dict[str, Any]] = []

        for q in qualities:
            jpg = encode_jpeg_for_ly(
                base_img,
                rotation_deg=rot,
                brightness_pct=brightness_pct,
                start_quality=int(q),
            )
            # Warm up 1 frame before timing
            if not self.send_jpeg(jpg):  # type: ignore[attr-defined]
                return {"ok": False, "error": getattr(self, "status_text", "USB 传输中断"), "results": results}
            samples_ms: list[float] = []
            write_samples: list[float] = []
            ack_samples: list[float] = []
            for _ in range(n_frames):
                t0 = time.perf_counter()
                ok = self.send_jpeg(jpg)  # type: ignore[attr-defined]
                dt_ms = (time.perf_counter() - t0) * 1000.0
                if not ok:
                    return {"ok": False, "error": getattr(self, "status_text", "USB 传输中断"), "results": results}
                samples_ms.append(dt_ms)
                write_samples.append(self.last_write_ms)
                ack_samples.append(self.last_ack_ms)
            avg_ms = sum(samples_ms) / len(samples_ms)
            min_ms = min(samples_ms)
            max_ms = max(samples_ms)
            usb_fps = min(float(self.panel_refresh_hz), 1000.0 / max(1.0, avg_ms))
            results.append(
                {
                    "quality": int(q),
                    "jpeg_bytes": len(jpg),
                    "jpeg_kb": round(len(jpg) / 1024.0, 1),
                    "avg_send_ms": round(avg_ms, 2),
                    "avg_write_ms": round(sum(write_samples) / len(write_samples), 2),
                    "avg_ack_ms": round(sum(ack_samples) / len(ack_samples), 2),
                    "min_send_ms": round(min_ms, 2),
                    "max_send_ms": round(max_ms, 2),
                    "usb_fps": round(usb_fps, 2),
                }
            )

        best = max(results, key=lambda r: (r["usb_fps"], r["quality"])) if results else None
        # Pick highest quality within 1.5 FPS of max throughput, else fastest
        recommended = best
        if results and best is not None:
            top_fps = best["usb_fps"]
            near_best = [r for r in results if r["usb_fps"] >= top_fps - 1.5]
            if near_best:
                recommended = max(near_best, key=lambda r: r["quality"])

        return {
            "ok": True,
            "pid": f"0x{getattr(self, 'pid', PID_LY):04X}",
            "pm": self.handshake_info.pm if self.handshake_info else 0,
            "sub": self.handshake_info.sub if self.handshake_info else 0,
            "panel_refresh_hz": self.panel_refresh_hz,
            "recommended_quality": recommended["quality"] if recommended else 84,
            "recommended_max_fps": recommended["usb_fps"] if recommended else 30.0,
            "results": results,
        }


def _query_registry_interface_guids() -> list[str]:
    """Read DeviceInterfaceGUIDs for VID_0416&PID_5408/5409 from Windows Registry."""
    guids: list[str] = []
    if os.name != "nt":
        return list(_DEFAULT_GUIDS)
    try:
        import winreg

        for pid_hex in ("5408", "5409"):
            base_key = rf"SYSTEM\CurrentControlSet\Enum\USB\VID_0416&PID_{pid_hex}"
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base_key) as k:
                    idx = 0
                    while True:
                        try:
                            sub_name = winreg.EnumKey(k, idx)
                            idx += 1
                        except OSError:
                            break
                        try:
                            with winreg.OpenKey(k, rf"{sub_name}\Device Parameters") as dp:
                                val, _ = winreg.QueryValueEx(dp, "DeviceInterfaceGUIDs")
                                if isinstance(val, list):
                                    guids.extend(str(x) for x in val if x)
                                elif isinstance(val, str) and val:
                                    guids.append(val)
                        except OSError:
                            continue
            except OSError:
                continue
    except Exception:
        pass
    for g in _DEFAULT_GUIDS:
        if g not in guids:
            guids.append(g)
    return guids


def _is_trcc_running() -> bool:
    if os.name != "nt":
        return False
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq TRCC.exe", "/NH"],
            text=True,
            creationflags=0x08000000,
            timeout=2,
        )
        return "TRCC.exe" in out
    except Exception:
        return False


if os.name == "nt":
    _setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _winusb = ctypes.WinDLL("winusb", use_last_error=True)

    _DIGCF_PRESENT = 0x00000002
    _DIGCF_DEVICEINTERFACE = 0x00000010
    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    _GENERIC_READ = 0x80000000
    _GENERIC_WRITE = 0x40000000
    _FILE_SHARE_READ = 0x00000001
    _FILE_SHARE_WRITE = 0x00000002
    _OPEN_EXISTING = 3
    _FILE_ATTRIBUTE_NORMAL = 0x00000080
    _FILE_FLAG_OVERLAPPED = 0x40000000
    _PIPE_TRANSFER_TIMEOUT = 0x03
    _USBD_PIPE_TYPE_BULK = 2

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class _SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("InterfaceClassGuid", _GUID),
            ("Flags", wintypes.DWORD),
            ("Reserved", ctypes.c_size_t),
        ]

    class _USB_INTERFACE_DESCRIPTOR(ctypes.Structure):
        _fields_ = [
            ("bLength", ctypes.c_ubyte),
            ("bDescriptorType", ctypes.c_ubyte),
            ("bInterfaceNumber", ctypes.c_ubyte),
            ("bAlternateSetting", ctypes.c_ubyte),
            ("bNumEndpoints", ctypes.c_ubyte),
            ("bInterfaceClass", ctypes.c_ubyte),
            ("bInterfaceSubClass", ctypes.c_ubyte),
            ("bInterfaceProtocol", ctypes.c_ubyte),
            ("iInterface", ctypes.c_ubyte),
        ]

    class _WINUSB_PIPE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PipeType", ctypes.c_int),
            ("PipeId", ctypes.c_ubyte),
            ("MaximumPacketSize", wintypes.USHORT),
            ("Interval", ctypes.c_ubyte),
        ]

    class _WINUSB_SETUP_PACKET(ctypes.Structure):
        _pack_ = 1
        _fields_ = [
            ("RequestType", ctypes.c_ubyte),
            ("Request", ctypes.c_ubyte),
            ("Value", wintypes.USHORT),
            ("Index", wintypes.USHORT),
            ("Length", wintypes.USHORT),
        ]

    class _SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _shell32.IsUserAnAdmin.argtypes = []
    _shell32.IsUserAnAdmin.restype = wintypes.BOOL
    _shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    _shell32.ShellExecuteExW.restype = wintypes.BOOL
    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.GetExitCodeProcess.restype = wintypes.BOOL

    _setupapi.SetupDiGetClassDevsW.argtypes = [
        ctypes.POINTER(_GUID),
        wintypes.LPCWSTR,
        wintypes.HWND,
        wintypes.DWORD,
    ]
    _setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p

    _setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(_GUID),
        wintypes.DWORD,
        ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA),
    ]
    _setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL

    _setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA),
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    _setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL

    _setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    _setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

    _kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    _kernel32.CreateFileW.restype = ctypes.c_void_p
    _kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _winusb.WinUsb_Initialize.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    _winusb.WinUsb_Initialize.restype = wintypes.BOOL
    _winusb.WinUsb_Free.argtypes = [ctypes.c_void_p]
    _winusb.WinUsb_Free.restype = wintypes.BOOL
    _winusb.WinUsb_QueryInterfaceSettings.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ubyte,
        ctypes.POINTER(_USB_INTERFACE_DESCRIPTOR),
    ]
    _winusb.WinUsb_QueryInterfaceSettings.restype = wintypes.BOOL
    _winusb.WinUsb_QueryPipe.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ubyte,
        ctypes.c_ubyte,
        ctypes.POINTER(_WINUSB_PIPE_INFORMATION),
    ]
    _winusb.WinUsb_QueryPipe.restype = wintypes.BOOL
    _winusb.WinUsb_SetPipePolicy.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ubyte,
        wintypes.ULONG,
        wintypes.ULONG,
        ctypes.c_void_p,
    ]
    _winusb.WinUsb_SetPipePolicy.restype = wintypes.BOOL
    _winusb.WinUsb_WritePipe.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ubyte,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
        ctypes.c_void_p,
    ]
    _winusb.WinUsb_WritePipe.restype = wintypes.BOOL
    _winusb.WinUsb_ReadPipe.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ubyte,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
        ctypes.c_void_p,
    ]
    _winusb.WinUsb_ReadPipe.restype = wintypes.BOOL
    _winusb.WinUsb_ResetPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte]
    _winusb.WinUsb_ResetPipe.restype = wintypes.BOOL
    _winusb.WinUsb_FlushPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte]
    _winusb.WinUsb_FlushPipe.restype = wintypes.BOOL
    _winusb.WinUsb_AbortPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte]
    _winusb.WinUsb_AbortPipe.restype = wintypes.BOOL
    _winusb.WinUsb_SetCurrentAlternateSetting.argtypes = [ctypes.c_void_p, ctypes.c_ubyte]
    _winusb.WinUsb_SetCurrentAlternateSetting.restype = wintypes.BOOL
    _winusb.WinUsb_ControlTransfer.argtypes = [
        ctypes.c_void_p,
        _WINUSB_SETUP_PACKET,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
        ctypes.c_void_p,
    ]
    _winusb.WinUsb_ControlTransfer.restype = wintypes.BOOL


def device_path_to_instance_id(dev_path: str) -> str:
    """Convert a WinUSB interface path (\\\\?\\usb#vid_0416&pid_5408#...) to PnP InstanceId."""
    raw = (dev_path or "").strip()
    if raw.startswith(("\\\\?\\", "\\\\.\\")):
        raw = raw[4:]
    parts = [p for p in raw.split("#") if p]
    if len(parts) >= 3 and parts[0].lower() == "usb":
        return f"{parts[0].upper()}\\{parts[1].upper()}\\{parts[2].upper()}"
    return ""


def _find_connected_pnp_instance_id() -> str:
    if os.name != "nt":
        return ""
    for dev_path, _pid in discover_trofeo_devices():
        iid = device_path_to_instance_id(dev_path)
        if iid:
            return iid
    try:
        out = subprocess.check_output(
            ["pnputil", "/enum-devices", "/connected"],
            text=True,
            creationflags=0x08000000,
            timeout=4,
        )
        for line in out.splitlines():
            if "VID_0416&PID_5408" in line.upper() or "VID_0416&PID_5409" in line.upper():
                if ":" in line:
                    return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return ""


def restart_usb_pnp_device(instance_id: str, allow_uac: bool = True) -> tuple[bool, str]:
    """Restart the Windows USB PnP node (equivalent to unplugging & replugging the USB cable)."""
    if os.name != "nt":
        return False, "仅 Windows 支持 pnputil 设备重启"
    iid = (instance_id or "").strip() or _find_connected_pnp_instance_id()
    if not iid:
        return False, "未找到利民 USB 设备实例 ID"

    is_admin = False
    try:
        is_admin = bool(_shell32.IsUserAnAdmin())
    except Exception:
        pass

    if is_admin:
        try:
            proc = subprocess.run(
                ["pnputil", "/restart-device", iid],
                capture_output=True,
                text=True,
                creationflags=0x08000000,
                timeout=12,
            )
            if proc.returncode == 0:
                return True, f"已重启 USB 设备节点 ({iid})"
            msg = (proc.stderr or proc.stdout or f"returncode={proc.returncode}").strip()
            return False, f"pnputil 重启失败: {msg}"
        except Exception as exc:
            return False, f"pnputil 执行异常: {exc}"

    if not allow_uac:
        return False, "需要管理员权限执行 USB 端口软重启（请在桌面端点击一键唤醒并确认授权）"

    sei = _SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    sei.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = "pnputil.exe"
    sei.lpParameters = f'/restart-device "{iid}"'
    sei.nShow = 0  # SW_HIDE
    if not _shell32.ShellExecuteExW(ctypes.byref(sei)):
        err = ctypes.get_last_error()
        return False, "用户取消了管理员授权" if err == 1223 else f"提权执行失败 (WinError {err})"
    if sei.hProcess:
        try:
            _kernel32.WaitForSingleObject(sei.hProcess, 12000)
            code = wintypes.DWORD(1)
            _kernel32.GetExitCodeProcess(sei.hProcess, ctypes.byref(code))
            if code.value == 0:
                return True, f"已通过系统端口软重启唤醒 USB 设备 ({iid})"
            return False, f"USB 设备重启返回码 {code.value}"
        finally:
            _kernel32.CloseHandle(sei.hProcess)
    return True, f"已触发 USB 设备重启 ({iid})"


def _parse_guid(guid_str: str) -> "_GUID":
    import uuid

    u = uuid.UUID(guid_str.strip("{}"))
    g = _GUID()
    g.Data1 = u.time_low
    g.Data2 = u.time_mid
    g.Data3 = u.time_hi_version
    b = u.bytes
    for i in range(8):
        g.Data4[i] = b[8 + i]
    return g


def discover_trofeo_devices() -> list[tuple[str, int]]:
    """Find connected Thermalright Trofeo Vision 9.16 WinUSB device paths and PIDs."""
    if os.name != "nt":
        return []
    found: list[tuple[str, int]] = []
    seen: set[str] = set()
    cb_detail = 8 if sys.maxsize > 2**32 else 6

    for guid_str in _query_registry_interface_guids():
        try:
            guid = _parse_guid(guid_str)
        except Exception:
            continue
        dev_info = _setupapi.SetupDiGetClassDevsW(
            ctypes.byref(guid),
            None,
            None,
            _DIGCF_PRESENT | _DIGCF_DEVICEINTERFACE,
        )
        if not dev_info or dev_info == _INVALID_HANDLE_VALUE:
            continue
        try:
            idx = 0
            while True:
                iface = _SP_DEVICE_INTERFACE_DATA()
                iface.cbSize = ctypes.sizeof(_SP_DEVICE_INTERFACE_DATA)
                if not _setupapi.SetupDiEnumDeviceInterfaces(
                    dev_info, None, ctypes.byref(guid), idx, ctypes.byref(iface)
                ):
                    break
                idx += 1
                req = wintypes.DWORD(0)
                _setupapi.SetupDiGetDeviceInterfaceDetailW(
                    dev_info, ctypes.byref(iface), None, 0, ctypes.byref(req), None
                )
                if req.value <= cb_detail:
                    continue
                buf = ctypes.create_string_buffer(req.value)
                struct.pack_into("<I", buf, 0, cb_detail)
                if not _setupapi.SetupDiGetDeviceInterfaceDetailW(
                    dev_info,
                    ctypes.byref(iface),
                    buf,
                    req.value,
                    ctypes.byref(req),
                    None,
                ):
                    continue
                raw_path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
                low = raw_path.lower()
                if "vid_0416&pid_5408" in low:
                    pid = PID_LY
                elif "vid_0416&pid_5409" in low:
                    pid = PID_LY1
                else:
                    continue
                if low not in seen:
                    seen.add(low)
                    found.append((raw_path, pid))
        finally:
            _setupapi.SetupDiDestroyDeviceInfoList(dev_info)
    return found


class PyUsbLyBackend(_UsbTelemetryMixin):
    """Cross-platform libusb/pyusb LY Bulk driver for macOS & Linux (0416:5408 / 0416:5409)."""

    def __init__(self) -> None:
        self._dev = None
        self._ep_out: int = 0x01
        self._ep_in: int = 0x81
        self.pid: int = PID_LY
        self.handshake_info: Optional[HandshakeInfo] = None
        self.status_text: str = "正在探测 USB 屏幕..."
        self.connected: bool = False
        self._init_telemetry()

    def _get_backend(self):
        import usb.backend.libusb1 as libusb1  # type: ignore

        candidates = []
        if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
            candidates.append(str(Path(sys._MEIPASS) / "libusb-1.0.dylib"))  # type: ignore[attr-defined]
            candidates.append(str(Path(sys.executable).parent / "libusb-1.0.dylib"))
        candidates.extend(
            [
                "/opt/homebrew/lib/libusb-1.0.dylib",
                "/usr/local/lib/libusb-1.0.dylib",
                "/opt/local/lib/libusb-1.0.dylib",
            ]
        )
        return libusb1.get_backend(
            find_library=lambda name: next((c for c in candidates if os.path.exists(c)), None)
        )

    def close(self) -> None:
        if self._dev is not None:
            try:
                import usb.util  # type: ignore

                usb.util.dispose_resources(self._dev)
            except Exception:
                pass
            self._dev = None
        self.connected = False
        self.handshake_info = None
        self._reset_telemetry()

    def connect(self) -> bool:
        self.close()
        try:
            import usb.core  # type: ignore
            import usb.util  # type: ignore
        except Exception as exc:
            self.status_text = f"未安装 pyusb ({exc})"
            return False

        backend = self._get_backend()
        dev = None
        for pid in (PID_LY, PID_LY1):
            dev = usb.core.find(idVendor=VID_THERMALRIGHT, idProduct=pid, backend=backend)
            if dev is not None:
                self.pid = pid
                break
        if dev is None:
            self.status_text = "未检测到利民屏幕 (0416:5408)"
            return False

        try:
            if sys.platform.startswith("linux") and dev.is_kernel_driver_active(0):
                dev.detach_kernel_driver(0)
        except Exception:
            pass

        try:
            dev.set_configuration()
            cfg = dev.get_active_configuration()
            intf = cfg[(0, 0)]
            ep_out = usb.util.find_descriptor(
                intf,
                custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT
                and usb.util.endpoint_type(e.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK,
            )
            ep_in = usb.util.find_descriptor(
                intf,
                custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_IN
                and usb.util.endpoint_type(e.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK,
            )
            self._ep_out = ep_out.bEndpointAddress if ep_out else 0x01
            self._ep_in = ep_in.bEndpointAddress if ep_in else 0x81
            try:
                dev.write(self._ep_out, build_handshake_packet(), timeout=2000)
                reply = bytes(dev.read(self._ep_in, _HANDSHAKE_READ_SIZE, timeout=1000))
            except Exception:
                dev.reset()
                time.sleep(0.25)
                dev.set_configuration()
                dev.write(self._ep_out, build_handshake_packet(), timeout=2000)
                reply = bytes(dev.read(self._ep_in, _HANDSHAKE_READ_SIZE, timeout=1000))
            info = parse_handshake_reply(reply, pid=self.pid)
        except Exception as exc:
            try:
                usb.util.dispose_resources(dev)
            except Exception:
                pass
            self.status_text = f"USB 连接失败 ({exc})"
            return False

        self._dev = dev
        self.handshake_info = info
        self.connected = True
        self.status_text = f"已连接 Trofeo 9.16 (0x{self.pid:04X} · PM={info.pm} · SUB={info.sub})"
        return True

    def wake_device(self, allow_os_restart: bool = True) -> dict[str, Any]:
        """Attempt software USB reset and handshake recovery on macOS/Linux."""
        if self._dev is not None:
            try:
                self._dev.reset()
                time.sleep(0.5)
            except Exception:
                pass
        self.close()
        if self.connect():
            return {"ok": True, "method": "libusb_reset", "status_text": self.status_text}
        return {"ok": False, "method": "libusb_reset", "error": self.status_text}

    def send_jpeg(self, jpeg_bytes: bytes) -> bool:
        if not self.connected or self._dev is None:
            return False
        t0 = time.perf_counter()
        frame = build_ly_frame_chunks(jpeg_bytes, pid=self.pid)
        total = len(frame)
        pos = 0
        try:
            while pos < total:
                rem = total - pos
                wsize = _USB_WRITE_SIZE if rem >= _USB_WRITE_SIZE else (min(2048, rem) if self.pid == PID_LY else rem)
                self._dev.write(self._ep_out, frame[pos : pos + wsize], timeout=5000)
                pos += _USB_WRITE_SIZE
            t_w = time.perf_counter()
            self._dev.read(self._ep_in, _HANDSHAKE_READ_SIZE, timeout=1000)
            t_a = time.perf_counter()
            self._record_send_sample(
                (t_a - t0) * 1000.0,
                len(jpeg_bytes),
                write_ms=(t_w - t0) * 1000.0,
                ack_ms=(t_a - t_w) * 1000.0,
            )
            return True
        except Exception as exc:
            self.close()
            self.status_text = f"USB 中断 ({exc})"
            return False

    def send_image(
        self,
        img: Image.Image,
        rotation_cfg: str = "auto",
        brightness_pct: int = 100,
        start_quality: int = 92,
    ) -> bool:
        rot = _resolve_rotation_deg(self.handshake_info, rotation_cfg)
        return self.send_jpeg(
            encode_jpeg_for_ly(img, rotation_deg=rot, brightness_pct=brightness_pct, start_quality=start_quality)
        )


class WinUsbLyDisplay(_UsbTelemetryMixin):
    """Unified LY Display controller: native WinUSB on Windows, libusb/PyUSB on macOS & Linux."""

    def __new__(cls):
        if os.name == "nt":
            return super().__new__(cls)
        return PyUsbLyBackend()

    def __init__(self) -> None:
        self._dev_handle: Optional[int] = None
        self._winusb_handle: Optional[int] = None
        self._ep_out: int = 0x01
        self._ep_in: int = 0x81
        self.pid: int = PID_LY
        self.device_path: str = ""
        self.instance_id: str = ""
        self.handshake_info: Optional[HandshakeInfo] = None
        self.status_text: str = "正在探测 USB 屏幕..."
        self.connected: bool = False
        self._init_telemetry()

    def close(self) -> None:
        if os.name == "nt":
            if self._winusb_handle:
                try:
                    _winusb.WinUsb_Free(ctypes.c_void_p(self._winusb_handle))
                except Exception:
                    pass
                self._winusb_handle = None
            if self._dev_handle:
                try:
                    _kernel32.CloseHandle(ctypes.c_void_p(self._dev_handle))
                except Exception:
                    pass
                self._dev_handle = None
        self.connected = False
        self.handshake_info = None
        self._reset_telemetry()

    def connect(self) -> bool:
        """Discover, open WinUSB handle, query pipes, and execute LY handshake."""
        self.close()
        if os.name != "nt":
            self.status_text = "非 Windows 环境，仅启用网页/InfoPanel 预览模式"
            return False

        devices = discover_trofeo_devices()
        if not devices:
            self.status_text = "未检测到利民屏幕 (VID_0416&PID_5408)，请检查 USB 连接"
            return False

        path, pid = devices[0]
        self.pid = pid
        self.device_path = path
        self.instance_id = device_path_to_instance_id(path) or self.instance_id

        handle = _kernel32.CreateFileW(
            path,
            _GENERIC_READ | _GENERIC_WRITE,
            _FILE_SHARE_READ | _FILE_SHARE_WRITE,
            None,
            _OPEN_EXISTING,
            _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_OVERLAPPED,
            None,
        )
        if not handle or handle == _INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            if err in (5, 32) or _is_trcc_running():
                self.status_text = (
                    "USB 屏幕正被 TRCC 占用；如需直驱请先退出右下角 TRCC，"
                    "或直接在 InfoPanel 中添加 http://127.0.0.1:8765/frame.jpg"
                )
            else:
                self.status_text = f"无法打开 WinUSB 设备 (WinError {err})"
            return False

        self._dev_handle = handle
        w_handle = ctypes.c_void_p()
        if not _winusb.WinUsb_Initialize(ctypes.c_void_p(handle), ctypes.byref(w_handle)):
            err = ctypes.get_last_error()
            self.close()
            self.status_text = f"WinUsb_Initialize 失败 (WinError {err})"
            return False

        self._winusb_handle = w_handle.value
        if not self._discover_pipes():
            self.close()
            self.status_text = "未找到可用的 USB Bulk 端点"
            return False

        self._drain_in_pipe()
        self._reset_pipes()
        self._set_pipe_timeout(self._ep_out, 1500)
        self._set_pipe_timeout(self._ep_in, 1000)

        try:
            try:
                self._write_raw(self._ep_out, build_handshake_packet())
                reply = self._read_raw(self._ep_in, _HANDSHAKE_READ_SIZE)
            except OSError:
                self._soft_reset_device()
                self._write_raw(self._ep_out, build_handshake_packet())
                reply = self._read_raw(self._ep_in, _HANDSHAKE_READ_SIZE)
            info = parse_handshake_reply(reply, pid=self.pid)
        except Exception as exc:
            self.close()
            if _is_trcc_running():
                self.status_text = (
                    "LY 握手冲突（TRCC 正在占用屏幕）；请退出 TRCC 后自动接管，"
                    "或使用 InfoPanel 接入 /frame.jpg"
                )
            else:
                self.status_text = f"LY 握手失败: {exc}"
            return False

        self._set_pipe_timeout(self._ep_out, 3000)
        self.handshake_info = info
        self.connected = True
        self.status_text = (
            f"已直连 Trofeo Vision 9.16 (0x{self.pid:04X} · PM={info.pm} · SUB={info.sub})"
        )
        log.info(self.status_text)
        return True

    def _discover_pipes(self) -> bool:
        iface_desc = _USB_INTERFACE_DESCRIPTOR()
        if not _winusb.WinUsb_QueryInterfaceSettings(
            ctypes.c_void_p(self._winusb_handle), 0, ctypes.byref(iface_desc)
        ):
            return False
        ep_out = None
        ep_in = None
        for i in range(iface_desc.bNumEndpoints):
            pipe = _WINUSB_PIPE_INFORMATION()
            if _winusb.WinUsb_QueryPipe(
                ctypes.c_void_p(self._winusb_handle), 0, i, ctypes.byref(pipe)
            ):
                if pipe.PipeType == _USBD_PIPE_TYPE_BULK:
                    if (pipe.PipeId & 0x80) == 0 and ep_out is None:
                        ep_out = pipe.PipeId
                    elif (pipe.PipeId & 0x80) != 0 and ep_in is None:
                        ep_in = pipe.PipeId
        if ep_out is None or ep_in is None:
            return False
        self._ep_out = ep_out
        self._ep_in = ep_in
        return True

    def _drain_in_pipe(self, max_reads: int = 3) -> None:
        if os.name != "nt" or not self._winusb_handle:
            return
        self._set_pipe_timeout(self._ep_in, 120)
        try:
            for _ in range(max_reads):
                try:
                    self._read_raw(self._ep_in, _HANDSHAKE_READ_SIZE)
                except OSError:
                    break
        finally:
            self._set_pipe_timeout(self._ep_in, 1000)

    def _reset_pipes(self) -> None:
        if os.name != "nt" or not self._winusb_handle:
            return
        wh = ctypes.c_void_p(self._winusb_handle)
        try:
            _winusb.WinUsb_ResetPipe(wh, ctypes.c_ubyte(self._ep_out))
            _winusb.WinUsb_ResetPipe(wh, ctypes.c_ubyte(self._ep_in))
            _winusb.WinUsb_FlushPipe(wh, ctypes.c_ubyte(self._ep_in))
        except Exception:
            pass

    def _soft_reset_device(self) -> None:
        """4-stage non-elevated USB recovery: abort -> drain MCU IN FIFO -> reset/flush -> EP0 control reset."""
        if os.name != "nt" or not self._winusb_handle:
            return
        wh = ctypes.c_void_p(self._winusb_handle)
        try:
            _winusb.WinUsb_AbortPipe(wh, ctypes.c_ubyte(self._ep_out))
            _winusb.WinUsb_AbortPipe(wh, ctypes.c_ubyte(self._ep_in))
        except Exception:
            pass
        self._drain_in_pipe()
        self._reset_pipes()
        try:
            pkt_cfg = _WINUSB_SETUP_PACKET(0x00, 0x09, 1, 0, 0)  # SET_CONFIGURATION(1)
            tx = wintypes.ULONG(0)
            _winusb.WinUsb_ControlTransfer(wh, pkt_cfg, None, 0, ctypes.byref(tx), None)
            _winusb.WinUsb_SetCurrentAlternateSetting(wh, ctypes.c_ubyte(0))
            pkt_if = _WINUSB_SETUP_PACKET(0x01, 0x0B, 0, 0, 0)  # SET_INTERFACE(0, 0)
            _winusb.WinUsb_ControlTransfer(wh, pkt_if, None, 0, ctypes.byref(tx), None)
        except Exception:
            pass
        self._reset_pipes()
        time.sleep(0.12)

    def wake_device(self, allow_os_restart: bool = True) -> dict[str, Any]:
        """Multi-stage wake recovery: soft WinUSB/EP0 reset first, then PnP device restart if needed."""
        self.close()
        if self.connect():
            return {"ok": True, "method": "soft_reset", "status_text": self.status_text}

        if not allow_os_restart:
            return {"ok": False, "method": "soft_reset", "error": self.status_text}

        iid = self.instance_id or _find_connected_pnp_instance_id()
        ok_rst, msg = restart_usb_pnp_device(iid, allow_uac=True)
        if not ok_rst:
            return {"ok": False, "method": "pnp_restart", "error": msg, "instance_id": iid}

        time.sleep(1.8)
        for _ in range(3):
            if self.connect():
                return {
                    "ok": True,
                    "method": "pnp_restart",
                    "instance_id": iid,
                    "status_text": self.status_text,
                }
            time.sleep(0.8)
        return {
            "ok": False,
            "method": "pnp_restart",
            "instance_id": iid,
            "error": self.status_text or "设备重启后仍未响应握手，请尝试重新插拔 USB-C 线",
        }

    def _set_pipe_timeout(self, pipe_id: int, timeout_ms: int) -> None:
        val = wintypes.ULONG(timeout_ms)
        _winusb.WinUsb_SetPipePolicy(
            ctypes.c_void_p(self._winusb_handle),
            ctypes.c_ubyte(pipe_id),
            _PIPE_TRANSFER_TIMEOUT,
            ctypes.sizeof(val),
            ctypes.byref(val),
        )

    def _write_raw(self, pipe_id: int, data: bytes) -> None:
        buf = ctypes.create_string_buffer(data, len(data))
        transferred = wintypes.ULONG(0)
        ok = _winusb.WinUsb_WritePipe(
            ctypes.c_void_p(self._winusb_handle),
            ctypes.c_ubyte(pipe_id),
            buf,
            len(data),
            ctypes.byref(transferred),
            None,
        )
        if not ok:
            raise OSError(f"WinUsb_WritePipe failed (WinError {ctypes.get_last_error()})")

    def _read_raw(self, pipe_id: int, size: int) -> bytes:
        buf = ctypes.create_string_buffer(size)
        transferred = wintypes.ULONG(0)
        ok = _winusb.WinUsb_ReadPipe(
            ctypes.c_void_p(self._winusb_handle),
            ctypes.c_ubyte(pipe_id),
            buf,
            size,
            ctypes.byref(transferred),
            None,
        )
        if not ok:
            raise OSError(f"WinUsb_ReadPipe failed (WinError {ctypes.get_last_error()})")
        return buf.raw[: transferred.value]

    def send_jpeg(self, jpeg_bytes: bytes) -> bool:
        """Send one already-encoded JPEG frame over the LY bulk pipeline (zero-copy per-chunk)."""
        if not self.connected or not self._winusb_handle:
            return False
        t0 = time.perf_counter()
        frame = build_ly_frame_chunks(jpeg_bytes, pid=self.pid)
        total = len(frame)
        c_buf = ctypes.create_string_buffer(frame, total)
        base_addr = ctypes.addressof(c_buf)
        transferred = wintypes.ULONG(0)
        winusb_h = ctypes.c_void_p(self._winusb_handle)
        ep_out = ctypes.c_ubyte(self._ep_out)
        pos = 0
        try:
            while pos < total:
                rem = total - pos
                if rem >= _USB_WRITE_SIZE:
                    wsize = _USB_WRITE_SIZE
                else:
                    wsize = min(2048, rem) if self.pid == PID_LY else rem
                ok = _winusb.WinUsb_WritePipe(
                    winusb_h,
                    ep_out,
                    ctypes.c_void_p(base_addr + pos),
                    wsize,
                    ctypes.byref(transferred),
                    None,
                )
                if not ok:
                    raise OSError(f"WinUsb_WritePipe failed (WinError {ctypes.get_last_error()})")
                pos += _USB_WRITE_SIZE
            t_w = time.perf_counter()
            self._read_raw(self._ep_in, _HANDSHAKE_READ_SIZE)
            t_a = time.perf_counter()
            self._record_send_sample(
                (t_a - t0) * 1000.0,
                len(jpeg_bytes),
                write_ms=(t_w - t0) * 1000.0,
                ack_ms=(t_a - t_w) * 1000.0,
            )
            return True
        except Exception as exc:
            log.warning("LY USB send error: %s", exc)
            self.close()
            self.status_text = f"USB 传输中断，等待重连 ({exc})"
            return False

    def send_image(
        self,
        img: Image.Image,
        rotation_cfg: str = "auto",
        brightness_pct: int = 100,
        start_quality: int = 92,
    ) -> bool:
        """Encode PIL Image with resolved rotation & brightness and push to screen."""
        rot = _resolve_rotation_deg(self.handshake_info, rotation_cfg)
        jpg = encode_jpeg_for_ly(
            img,
            rotation_deg=rot,
            brightness_pct=brightness_pct,
            start_quality=start_quality,
        )
        return self.send_jpeg(jpg)
