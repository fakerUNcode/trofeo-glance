"""Windows SMTC media metadata, WASAPI loopback FFT spectrum, and LRC lyrics engine."""
from __future__ import annotations

import asyncio
import io
import json
import logging
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any, Optional
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
from PIL import Image

from .config import get_app_data_dir

log = logging.getLogger(__name__)

_LRC_TIME_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_BAND_COUNT = 48


def parse_lrc(text: str) -> list[tuple[float, str]]:
    """Parse LRC lyrics string into sorted [(timestamp_s, line_text), ...]."""
    entries: list[tuple[float, str]] = []
    if not text:
        return entries
    for raw in text.splitlines():
        matches = list(_LRC_TIME_RE.finditer(raw))
        if not matches:
            continue
        lyric = _LRC_TIME_RE.sub("", raw).strip()
        if not lyric:
            continue
        for m in matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac_s = m.group(3) or "0"
            if len(frac_s) == 1:
                frac = int(frac_s) / 10.0
            elif len(frac_s) == 2:
                frac = int(frac_s) / 100.0
            else:
                frac = int(frac_s) / 1000.0
            ts = mins * 60.0 + secs + frac
            entries.append((ts, lyric))
    entries.sort(key=lambda item: item[0])
    return entries


def resolve_lrc_line(
    entries: list[tuple[float, str]],
    position_s: float,
    offset_ms: int = 0,
) -> tuple[str, str, str, float]:
    """Return (prev_line, current_line, next_line, line_progress 0..1)."""
    if not entries:
        return "", "", "", 0.0
    pos = max(0.0, float(position_s) + float(offset_ms) / 1000.0)
    idx = -1
    for i, (ts, _txt) in enumerate(entries):
        if ts <= pos:
            idx = i
        else:
            break
    if idx < 0:
        return "", "", entries[0][1], 0.0
    prev_l = entries[idx - 1][1] if idx > 0 else ""
    cur_ts, cur_l = entries[idx]
    next_l = entries[idx + 1][1] if (idx + 1) < len(entries) else ""
    if (idx + 1) < len(entries):
        span = max(0.3, entries[idx + 1][0] - cur_ts)
    else:
        span = 4.0
    prog = max(0.0, min(1.0, (pos - cur_ts) / span))
    return prev_l, cur_l, next_l, prog


class MediaAudioService:
    """Non-blocking background SMTC + WASAPI Loopback FFT + LRC lyrics provider."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._smtc_thread: Optional[threading.Thread] = None
        self._audio_thread: Optional[threading.Thread] = None
        self._online_lyrics: bool = True
        self._lyrics_offset_ms: int = 0

        self._cover_key: tuple[str, str] = ("", "")
        self._cover_img: Optional[Image.Image] = None

        self._lyrics_cache_path = get_app_data_dir() / "lyrics_cache.json"
        self._lyrics_mem: dict[str, dict[str, Any]] = self._load_lyrics_cache()
        self._lyrics_inflight: set[tuple[str, str]] = set()
        self._active_lrc_key: tuple[str, str] = ("", "")
        self._active_lrc_entries: list[tuple[float, str]] = []

        self._bars: list[float] = [0.0] * _BAND_COUNT
        self._peaks: list[float] = [0.0] * _BAND_COUNT
        self._rms: float = 0.0
        self._audio_backend: str = "init"
        self._vinyl_phase_s: float = 0.0
        self._vinyl_last_mono: float = time.monotonic()
        self._music_proc_active: bool = False
        self._last_proc_check: float = 0.0

        self._media: dict[str, Any] = {
            "title": "",
            "artist": "",
            "album": "",
            "app_name": "",
            "is_playing": False,
            "music_app_active": False,
            "position_s": 0.0,
            "duration_s": 0.0,
            "progress": 0.0,
            "has_cover": False,
            "prev_lyric": "",
            "lyric": "",
            "next_lyric": "",
            "lyric_progress": 0.0,
            "bars": [0.0] * _BAND_COUNT,
            "peaks": [0.0] * _BAND_COUNT,
            "rms": 0.0,
            "audio_backend": "init",
            "updated_at": 0.0,
            "_pos_anchor": 0.0,
            "_pos_anchor_ts": 0.0,
        }

    def configure(self, online_lyrics: bool = True, offset_ms: int = 0) -> None:
        with self._lock:
            self._online_lyrics = bool(online_lyrics)
            self._lyrics_offset_ms = int(offset_ms or 0)

    def start(self) -> None:
        self._stop.clear()
        if os.name == "nt":
            if not self._smtc_thread or not self._smtc_thread.is_alive():
                self._smtc_thread = threading.Thread(target=self._run_smtc_loop, name="smtc-poller", daemon=True)
                self._smtc_thread.start()
            if not self._audio_thread or not self._audio_thread.is_alive():
                self._audio_thread = threading.Thread(target=self._run_audio_loop, name="wasapi-fft", daemon=True)
                self._audio_thread.start()
        elif sys.platform == "darwin":
            if not self._smtc_thread or not self._smtc_thread.is_alive():
                self._smtc_thread = threading.Thread(target=self._run_macos_media_loop, name="macos-media-poller", daemon=True)
                self._smtc_thread.start()
            with self._lock:
                self._audio_backend = "macos_applescript"
                self._media["audio_backend"] = "macos_applescript"
        else:
            with self._lock:
                self._audio_backend = "unsupported"
                self._media["audio_backend"] = "unsupported"

    def stop(self) -> None:
        self._stop.set()

    def get(self) -> dict[str, Any]:
        with self._lock:
            out = dict(self._media)
            now = time.time()
            now_mono = time.monotonic()
            dt = max(0.0, min(0.5, now_mono - self._vinyl_last_mono))
            self._vinyl_last_mono = now_mono
            if out.get("is_playing"):
                self._vinyl_phase_s += dt
            pos = float(out.get("_pos_anchor") or 0.0)
            dur = float(out.get("duration_s") or 0.0)
            if out.get("is_playing") and out.get("_pos_anchor_ts"):
                pos = pos + max(0.0, now - float(out["_pos_anchor_ts"]))
                if dur > 0:
                    pos = min(dur, pos)
            out["position_s"] = pos
            out["progress"] = max(0.0, min(1.0, pos / dur)) if dur > 0 else 0.0
            out["vinyl_phase_s"] = self._vinyl_phase_s
            if self._active_lrc_entries:
                p_l, c_l, n_l, lp = resolve_lrc_line(self._active_lrc_entries, pos, self._lyrics_offset_ms)
                out["prev_lyric"] = p_l
                out["lyric"] = c_l
                out["next_lyric"] = n_l
                out["lyric_progress"] = lp
            out["bars"] = list(self._bars)
            out["peaks"] = list(self._peaks)
            out["rms"] = float(self._rms)
            out["music_app_active"] = bool(self._music_proc_active)
            out["audio_backend"] = self._audio_backend
            out.pop("_pos_anchor", None)
            out.pop("_pos_anchor_ts", None)
            return out

    def get_cover_image(self) -> Optional[Image.Image]:
        with self._lock:
            return self._cover_img

    def _load_lyrics_cache(self) -> dict[str, dict[str, Any]]:
        try:
            if self._lyrics_cache_path.exists():
                raw = json.loads(self._lyrics_cache_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return raw
        except Exception:
            pass
        return {}

    def _save_lyrics_cache(self) -> None:
        try:
            self._lyrics_cache_path.parent.mkdir(parents=True, exist_ok=True)
            if len(self._lyrics_mem) > 300:
                keys = list(self._lyrics_mem.keys())[-200:]
                self._lyrics_mem = {k: self._lyrics_mem[k] for k in keys}
            self._lyrics_cache_path.write_text(
                json.dumps(self._lyrics_mem, ensure_ascii=False), encoding="utf-8"
            )
        except Exception:
            pass

    def _find_local_lrc(self, title: str, artist: str) -> str:
        lrc_dir = get_app_data_dir() / "lyrics"
        if not lrc_dir.exists():
            return ""
        clean = lambda s: re.sub(r'[\\/:*?"<>|]+', "_", (s or "").strip())
        t_c = clean(title)
        a_c = clean(artist)
        candidates = []
        if a_c and t_c:
            candidates.append(lrc_dir / f"{a_c} - {t_c}.lrc")
            candidates.append(lrc_dir / f"{t_c} - {a_c}.lrc")
        if t_c:
            candidates.append(lrc_dir / f"{t_c}.lrc")
        for p in candidates:
            if p.exists():
                try:
                    return p.read_text(encoding="utf-8", errors="ignore")
                except Exception:
                    pass
        return ""

    def _ensure_lyrics_for_track(self, title: str, artist: str, duration_s: float) -> None:
        key = (title.strip(), artist.strip())
        if not key[0]:
            with self._lock:
                self._active_lrc_key = ("", "")
                self._active_lrc_entries = []
            return
        with self._lock:
            if key == self._active_lrc_key:
                return
            self._active_lrc_key = key
            self._active_lrc_entries = []

        local_lrc = self._find_local_lrc(key[0], key[1])
        if local_lrc:
            entries = parse_lrc(local_lrc)
            with self._lock:
                if self._active_lrc_key == key:
                    self._active_lrc_entries = entries
            return

        cache_id = f"{key[1].lower()}::{key[0].lower()}"
        with self._lock:
            cached = self._lyrics_mem.get(cache_id)
            if cached:
                age = time.time() - float(cached.get("ts") or 0)
                if cached.get("lrc"):
                    self._active_lrc_entries = parse_lrc(str(cached["lrc"]))
                    return
                if age < 86400:
                    return
            if not self._online_lyrics or key in self._lyrics_inflight:
                return
            self._lyrics_inflight.add(key)

        threading.Thread(
            target=self._fetch_online_lyrics_worker,
            args=(key, cache_id, duration_s),
            daemon=True,
        ).start()

    def _fetch_online_lyrics_worker(self, key: tuple[str, str], cache_id: str, duration_s: float) -> None:
        title, artist = key
        lrc_text = ""
        try:
            params: dict[str, Any] = {"track_name": title}
            if artist:
                params["artist_name"] = artist
            if duration_s > 5:
                params["duration"] = int(round(duration_s))
            url = "https://lrclib.net/api/get?" + urlencode(params)
            req = Request(url, headers={"User-Agent": "TrofeoGlance/3.0 (https://github.com)"})
            with urlopen(req, timeout=3.5) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                if isinstance(data, dict):
                    lrc_text = str(data.get("syncedLyrics") or "")
        except Exception:
            lrc_text = ""
        finally:
            with self._lock:
                self._lyrics_inflight.discard(key)
                self._lyrics_mem[cache_id] = {"ts": time.time(), "lrc": lrc_text}
                self._save_lyrics_cache()
                if self._active_lrc_key == key and lrc_text:
                    self._active_lrc_entries = parse_lrc(lrc_text)

    def _refresh_music_proc_flag(self) -> bool:
        now_m = time.monotonic()
        if (now_m - self._last_proc_check) < 2.0:
            return self._music_proc_active
        self._last_proc_check = now_m
        music_keys = (
            "cloudmusic",
            "qqmusic",
            "spotify",
            "applemusic",
            "kugou",
            "kuwo",
            "lx-music",
            "yesplaymusic",
            "foobar2000",
            "musicbee",
            "aimp",
            "potplayer",
            "vlc",
        )
        hit = False
        try:
            import psutil  # type: ignore

            for p in psutil.process_iter(["name"]):
                nm = str(p.info.get("name") or "").lower()
                if nm and any(k in nm for k in music_keys):
                    hit = True
                    break
        except Exception:
            pass
        self._music_proc_active = hit
        return hit

    def _run_macos_media_loop(self) -> None:
        script = (
            'tell application "System Events"\n'
            '  set procs to name of every process\n'
            'end tell\n'
            'if procs contains "Spotify" then\n'
            '  tell application "Spotify"\n'
            '    if player state is playing then\n'
            '      return "Spotify||playing||" & (name of current track) & "||" & (artist of current track) & "||" & (album of current track) & "||" & (player position as string) & "||" & ((duration of current track) / 1000 as string)\n'
            '    end if\n'
            '  end tell\n'
            'end if\n'
            'if procs contains "Music" then\n'
            '  tell application "Music"\n'
            '    if player state is playing then\n'
            '      return "Music||playing||" & (name of current track) & "||" & (artist of current track) & "||" & (album of current track) & "||" & (player position as string) & "||" & (duration of current track as string)\n'
            '    end if\n'
            '  end tell\n'
            'end if\n'
            'return ""'
        )
        while not self._stop.is_set():
            try:
                self._refresh_music_proc_flag()
                out = subprocess.check_output(["osascript", "-e", script], text=True, timeout=2.5).strip()
                now = time.time()
                if out and "||" in out:
                    parts = out.split("||")
                    app_nm = parts[0] if len(parts) > 0 else "Music"
                    is_pl = (parts[1] == "playing") if len(parts) > 1 else False
                    title = parts[2].strip() if len(parts) > 2 else ""
                    artist = parts[3].strip() if len(parts) > 3 else ""
                    album = parts[4].strip() if len(parts) > 4 else ""
                    try:
                        pos_s = float(parts[5]) if len(parts) > 5 else 0.0
                    except ValueError:
                        pos_s = 0.0
                    try:
                        dur_s = float(parts[6]) if len(parts) > 6 else 0.0
                    except ValueError:
                        dur_s = 0.0
                    with self._lock:
                        self._media.update(
                            {
                                "title": title,
                                "artist": artist,
                                "album": album,
                                "app_name": app_nm,
                                "is_playing": is_pl,
                                "duration_s": max(0.0, dur_s),
                                "_pos_anchor": max(0.0, pos_s),
                                "_pos_anchor_ts": now,
                                "updated_at": now,
                            }
                        )
                    self._ensure_lyrics_for_track(title, artist, max(0.0, dur_s))
                else:
                    with self._lock:
                        self._media["is_playing"] = False
            except Exception as exc:
                log.debug("macOS media poll error: %s", exc)
            self._stop.wait(1.0)

    def _run_smtc_loop(self) -> None:
        try:
            asyncio.run(self._smtc_async_loop())
        except Exception as exc:
            log.debug("SMTC loop stopped: %s", exc)

    async def _smtc_async_loop(self) -> None:
        try:
            from winrt.windows.media.control import (
                GlobalSystemMediaTransportControlsSessionManager as SessionMgr,
                GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlayStatus,
            )
            from winrt.windows.storage.streams import Buffer, InputStreamOptions
        except Exception as exc:
            log.info("WinRT SMTC unavailable: %s", exc)
            return

        music_apps = (
            "cloudmusic",
            "qqmusic",
            "spotify",
            "applemusic",
            "music",
            "kugou",
            "kuwo",
            "lx-music",
            "yesplaymusic",
            "foobar",
            "musicbee",
            "aimp",
            "potplayer",
        )
        mgr = None
        while not self._stop.is_set():
            try:
                self._refresh_music_proc_flag()
                if mgr is None:
                    mgr = await SessionMgr.request_async()
                cur_session = mgr.get_current_session()
                sessions = list(mgr.get_sessions() or [])
                if cur_session is not None and not sessions:
                    sessions = [cur_session]

                session = None
                best_score = -1
                cur_id = str(cur_session.source_app_user_model_id or "") if cur_session else ""
                for s in sessions:
                    try:
                        pb_s = s.get_playback_info()
                        playing_s = bool(pb_s and pb_s.playback_status == PlayStatus.PLAYING)
                        aid = str(s.source_app_user_model_id or "").lower()
                        is_mus = any(k in aid for k in music_apps)
                        score = (100 if playing_s else 0) + (20 if is_mus else 0) + (5 if aid == cur_id.lower() else 0)
                        if score > best_score:
                            best_score = score
                            session = s
                    except Exception:
                        continue
                if session is None:
                    session = cur_session

                if session is None:
                    with self._lock:
                        self._media.update(
                            {
                                "title": "",
                                "artist": "",
                                "album": "",
                                "app_name": "",
                                "is_playing": False,
                                "position_s": 0.0,
                                "duration_s": 0.0,
                                "has_cover": False,
                                "prev_lyric": "",
                                "lyric": "",
                                "next_lyric": "",
                                "_pos_anchor": 0.0,
                                "_pos_anchor_ts": time.time(),
                                "updated_at": time.time(),
                            }
                        )
                        self._cover_key = ("", "")
                        self._cover_img = None
                    await asyncio.sleep(0.8)
                    continue

                pb = session.get_playback_info()
                is_playing = bool(pb and pb.playback_status == PlayStatus.PLAYING)
                tl = session.get_timeline_properties()
                pos_s = tl.position.total_seconds() if (tl and tl.position) else 0.0
                dur_s = tl.end_time.total_seconds() if (tl and tl.end_time) else 0.0
                app_id = str(session.source_app_user_model_id or "").split("!")[0]
                if app_id.lower().endswith(".exe"):
                    app_id = app_id[:-4]

                props = await session.try_get_media_properties_async()
                title = str(props.title or "").strip() if props else ""
                artist = str(props.artist or "").strip() if props else ""
                album = str(props.album_title or "").strip() if props else ""

                track_key = (title, artist)
                need_cover = bool(props and props.thumbnail and track_key != self._cover_key and title)
                new_cover: Optional[Image.Image] = None
                if need_cover and props and props.thumbnail:
                    try:
                        stream = await props.thumbnail.open_read_async()
                        sz = int(stream.size or 0)
                        if 0 < sz < 8_000_000:
                            buf = Buffer(sz)
                            await stream.read_async(buf, sz, InputStreamOptions.READ_AHEAD)
                            raw = bytes(buf)
                            im = Image.open(io.BytesIO(raw)).convert("RGBA")
                            im.thumbnail((256, 256), Image.Resampling.LANCZOS)
                            new_cover = im
                    except Exception:
                        new_cover = None

                now = time.time()
                with self._lock:
                    if track_key != self._cover_key:
                        self._cover_key = track_key
                        self._cover_img = new_cover
                    self._media.update(
                        {
                            "title": title,
                            "artist": artist,
                            "album": album,
                            "app_name": app_id,
                            "is_playing": is_playing,
                            "duration_s": max(0.0, float(dur_s)),
                            "has_cover": self._cover_img is not None,
                            "_pos_anchor": max(0.0, float(pos_s)),
                            "_pos_anchor_ts": now,
                            "updated_at": now,
                        }
                    )
                self._ensure_lyrics_for_track(title, artist, max(0.0, float(dur_s)))
            except Exception as exc:
                log.debug("SMTC poll error: %s", exc)
                mgr = None
            await asyncio.sleep(0.75)

    def _run_audio_loop(self) -> None:
        try:
            import pyaudiowpatch as pyaudio  # type: ignore
        except Exception as exc:
            log.info("pyaudiowpatch unavailable (%s), audio FFT disabled", exc)
            with self._lock:
                self._audio_backend = "unavailable"
            return

        agc_peak = 0.05
        while not self._stop.is_set():
            pa = None
            stream = None
            try:
                pa = pyaudio.PyAudio()
                dev = pa.get_default_wasapi_loopback()
                if not dev:
                    raise RuntimeError("No WASAPI loopback device")
                rate = int(dev.get("defaultSampleRate") or 48000)
                ch = max(1, int(dev.get("maxInputChannels") or 2))
                chunk = 1024
                stream = pa.open(
                    format=pyaudio.paInt16,
                    channels=ch,
                    rate=rate,
                    frames_per_buffer=chunk,
                    input=True,
                    input_device_index=int(dev["index"]),
                )
                with self._lock:
                    self._audio_backend = "wasapi_fft"

                freqs = np.fft.rfftfreq(chunk, 1.0 / rate)
                edges = np.geomspace(36.0, min(15000.0, rate * 0.45), _BAND_COUNT + 1)
                band_masks = []
                for bi in range(_BAND_COUNT):
                    mask = (freqs >= edges[bi]) & (freqs < edges[bi + 1])
                    if not np.any(mask):
                        nearest = int(np.argmin(np.abs(freqs - (edges[bi] + edges[bi + 1]) * 0.5)))
                        mask = np.zeros_like(freqs, dtype=bool)
                        mask[nearest] = True
                    band_masks.append(mask)
                hann = np.hanning(chunk).astype(np.float32)

                last_audio_mono = time.monotonic()
                while not self._stop.is_set():
                    avail = stream.get_read_available()
                    if avail < chunk:
                        self._stop.wait(0.008)
                        continue
                    # Drain backlog so spectrum stays real-time
                    raw = stream.read(chunk, exception_on_overflow=False)
                    while stream.get_read_available() >= chunk:
                        raw = stream.read(chunk, exception_on_overflow=False)

                    now_audio_mono = time.monotonic()
                    audio_dt = max(0.004, min(0.15, now_audio_mono - last_audio_mono))
                    last_audio_mono = now_audio_mono

                    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                    if ch > 1:
                        samples = samples.reshape(-1, ch).mean(axis=1)
                    if len(samples) < chunk:
                        continue
                    rms = float(np.sqrt(np.mean(samples * samples)))
                    spec = np.abs(np.fft.rfft(samples[:chunk] * hann))
                    raw_bands = np.array([float(np.mean(spec[m])) for m in band_masks], dtype=np.float32)
                    # Gentle perceptual tilt toward highs
                    tilt = np.linspace(0.75, 1.65, _BAND_COUNT, dtype=np.float32)
                    raw_bands *= tilt

                    cur_max = float(np.max(raw_bands))
                    agc_decay = math.exp(-audio_dt / 2.65)
                    agc_peak = max(0.04, agc_peak * agc_decay, cur_max)
                    norm = np.clip(raw_bands / agc_peak, 0.0, 1.0)
                    # Slight gamma boost for lively low-volume visuals
                    norm = np.power(norm, 0.72)

                    atk_alpha = 1.0 - math.exp(-audio_dt / 0.024)
                    rel_alpha = 1.0 - math.exp(-audio_dt / 0.085)
                    peak_drop = 0.65 * audio_dt

                    with self._lock:
                        new_bars: list[float] = []
                        new_peaks: list[float] = []
                        for i in range(_BAND_COUNT):
                            tgt = float(norm[i])
                            prev = self._bars[i]
                            val = prev + (tgt - prev) * (atk_alpha if tgt > prev else rel_alpha)
                            pk = max(val, self._peaks[i] - peak_drop)
                            new_bars.append(round(val, 4))
                            new_peaks.append(round(pk, 4))
                        self._bars = new_bars
                        self._peaks = new_peaks
                        self._rms = round(min(1.0, rms * 4.0), 4)
            except Exception as exc:
                log.debug("WASAPI loopback standby (%s)", exc)
                with self._lock:
                    self._audio_backend = "standby"
                    self._bars = [round(b * 0.75, 4) for b in self._bars]
                    self._rms = 0.0
                self._stop.wait(4.0)
            finally:
                try:
                    if stream is not None:
                        stream.stop_stream()
                        stream.close()
                except Exception:
                    pass
                try:
                    if pa is not None:
                        pa.terminate()
                except Exception:
                    pass
