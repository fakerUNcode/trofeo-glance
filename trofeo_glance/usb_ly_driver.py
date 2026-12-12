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
from typing import Optional

from PIL import Image, ImageEnhance

log = logging.getLogger(__name__)

VID_THERMALRIGHT = 0x0416
PID_LY = 0x5408
PID_LY1 = 0x5409

PANEL_WIDTH = 1920
PANEL_HEIGHT = 462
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
) -> bytes:
    """Apply optional panel brightness scaling, rotate, and encode baseline 4:2:0 JPEG."""
    work = img.convert("RGB")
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

    for quality in (92, 86, 80, 72, 64, 55, 45):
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


class PyUsbLyBackend:
    """Cross-platform libusb/pyusb LY Bulk driver for macOS & Linux (0416:5408 / 0416:5409)."""

    def __init__(self) -> None:
        self._dev = None
        self._ep_out: int = 0x01
        self._ep_in: int = 0x81
        self.pid: int = PID_LY
        self.handshake_info: Optional[HandshakeInfo] = None
        self.status_text: str = "正在探测 USB 屏幕..."
        self.connected: bool = False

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
            dev.write(self._ep_out, build_handshake_packet(), timeout=5000)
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

    def send_jpeg(self, jpeg_bytes: bytes) -> bool:
        if not self.connected or self._dev is None:
            return False
        frame = build_ly_frame_chunks(jpeg_bytes, pid=self.pid)
        total = len(frame)
        pos = 0
        try:
            while pos < total:
                rem = total - pos
                wsize = _USB_WRITE_SIZE if rem >= _USB_WRITE_SIZE else (min(2048, rem) if self.pid == PID_LY else rem)
                self._dev.write(self._ep_out, frame[pos : pos + wsize], timeout=5000)
                pos += _USB_WRITE_SIZE
            self._dev.read(self._ep_in, _HANDSHAKE_READ_SIZE, timeout=1000)
            return True
        except Exception as exc:
            self.close()
            self.status_text = f"USB 中断 ({exc})"
            return False

    def send_image(
        self, img: Image.Image, rotation_cfg: str = "auto", brightness_pct: int = 100
    ) -> bool:
        rot = 0
        if rotation_cfg == "auto":
            rot = self.handshake_info.auto_rotation if self.handshake_info else 180
        else:
            try:
                rot = int(rotation_cfg) % 360
            except ValueError:
                rot = 0
        return self.send_jpeg(encode_jpeg_for_ly(img, rotation_deg=rot, brightness_pct=brightness_pct))


class WinUsbLyDisplay:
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
        self.handshake_info: Optional[HandshakeInfo] = None
        self.status_text: str = "正在探测 USB 屏幕..."
        self.connected: bool = False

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

        self._set_pipe_timeout(self._ep_out, 5000)
        self._set_pipe_timeout(self._ep_in, 1000)

        try:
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
        """Send one already-encoded JPEG frame over the LY bulk pipeline."""
        if not self.connected or not self._winusb_handle:
            return False
        frame = build_ly_frame_chunks(jpeg_bytes, pid=self.pid)
        total = len(frame)
        pos = 0
        try:
            while pos < total:
                rem = total - pos
                if rem >= _USB_WRITE_SIZE:
                    wsize = _USB_WRITE_SIZE
                else:
                    wsize = min(2048, rem) if self.pid == PID_LY else rem
                self._write_raw(self._ep_out, frame[pos : pos + wsize])
                pos += _USB_WRITE_SIZE
            self._read_raw(self._ep_in, _HANDSHAKE_READ_SIZE)
            return True
        except Exception as exc:
            log.warning("LY USB send error: %s", exc)
            self.close()
            self.status_text = f"USB 传输中断，等待重连 ({exc})"
            return False

    def send_image(
        self, img: Image.Image, rotation_cfg: str = "auto", brightness_pct: int = 100
    ) -> bool:
        """Encode PIL Image with resolved rotation & brightness and push to screen."""
        rot = 0
        if rotation_cfg == "auto":
            rot = self.handshake_info.auto_rotation if self.handshake_info else 180
        else:
            try:
                rot = int(rotation_cfg) % 360
            except ValueError:
                rot = 0
        jpg = encode_jpeg_for_ly(img, rotation_deg=rot, brightness_pct=brightness_pct)
        return self.send_jpeg(jpg)
