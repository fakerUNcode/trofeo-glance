"""Local weather fetcher with Windows native GPS geolocation, reverse-geocoding, and Open-Meteo."""
from __future__ import annotations

from datetime import datetime
import json
import logging
import os
from pathlib import Path
import ssl
import subprocess
import sys
import threading
import time
from typing import Optional
from urllib.parse import quote
from urllib.request import Request, urlopen

from .config import get_app_data_dir
from .models import WeatherInfo

log = logging.getLogger(__name__)


def _cache_path() -> Path:
    return get_app_data_dir() / "weather_cache.json"

_WMO_MAP: dict[int, tuple[str, str]] = {
    0: ("晴", "sun"),
    1: ("晴朗", "sun"),
    2: ("晴间多云", "partly_cloudy"),
    3: ("阴", "cloudy"),
    45: ("雾", "fog"),
    48: ("冻雾", "fog"),
    51: ("毛毛雨", "rain"),
    53: ("小雨", "rain"),
    55: ("中雨", "rain"),
    56: ("冻雨", "rain"),
    57: ("冻雨", "rain"),
    61: ("小雨", "rain"),
    63: ("中雨", "rain"),
    65: ("大雨", "rain"),
    66: ("冻雨", "rain"),
    67: ("强冻雨", "rain"),
    71: ("小雪", "snow"),
    73: ("中雪", "snow"),
    75: ("大雪", "snow"),
    77: ("米雪", "snow"),
    80: ("阵雨", "rain"),
    81: ("强阵雨", "rain"),
    82: ("暴雨", "rain"),
    85: ("阵雪", "snow"),
    86: ("强阵雪", "snow"),
    95: ("雷阵雨", "storm"),
    96: ("雷雨冰雹", "storm"),
    99: ("强雷暴", "storm"),
}

_CITY_ZH_FALLBACK: dict[str, str] = {
    "Beijing": "北京",
    "Shanghai": "上海",
    "Hangzhou": "杭州市",
    "Guangzhou": "广州",
    "Shenzhen": "深圳",
    "Nanjing": "南京",
    "Chengdu": "成都",
    "Wuhan": "武汉",
    "Xi'an": "西安",
    "Suzhou": "苏州",
    "Tianjin": "天津",
    "Chongqing": "重庆",
}


def _ssl_context() -> Optional[ssl.SSLContext]:
    try:
        import certifi  # type: ignore

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return None


def _http_json(url: str, timeout: float = 6.0) -> dict:
    req = Request(
        url,
        headers={
            "User-Agent": "TrofeoGlance/3.1",
            "Accept": "application/json",
        },
    )
    ctx = _ssl_context()
    try:
        with urlopen(req, timeout=timeout, context=ctx) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        # On macOS / Linux frozen bundles without cert store, fall back to system curl (uses Keychain/system CA)
        if sys.platform in ("darwin", "linux") or os.name != "nt":
            try:
                curl_bin = "/usr/bin/curl" if os.path.exists("/usr/bin/curl") else "curl"
                out = subprocess.check_output(
                    [
                        curl_bin,
                        "-sSL",
                        "--max-time",
                        str(max(2, int(round(timeout)))),
                        "-H",
                        "User-Agent: TrofeoGlance/3.1",
                        "-H",
                        "Accept: application/json",
                        url,
                    ],
                    text=True,
                    timeout=timeout + 2.0,
                )
                return json.loads(out)
            except Exception:
                pass
        raise exc


def map_wmo(code: int, is_day: bool = True) -> tuple[str, str]:
    zh, icon = _WMO_MAP.get(int(code), ("多云", "partly_cloudy"))
    if not is_day and icon == "sun":
        icon = "night_clear"
    return zh, icon


class WeatherService:
    """Periodic background weather updater prioritizing Windows native GPS."""

    def __init__(self, refresh_interval_s: float = 900.0) -> None:
        self._refresh_interval_s = refresh_interval_s
        self._lock = threading.RLock()
        self._info = self._load_cache()
        self._city_override: str = ""
        self._lat_override: Optional[float] = None
        self._lon_override: Optional[float] = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _load_cache(self) -> WeatherInfo:
        cp = _cache_path()
        if cp.exists():
            try:
                raw = json.loads(cp.read_text(encoding="utf-8"))
                return WeatherInfo(
                    city=raw.get("city", "定位中"),
                    temp_c=raw.get("temp_c"),
                    feels_like_c=raw.get("feels_like_c"),
                    temp_min_c=raw.get("temp_min_c"),
                    temp_max_c=raw.get("temp_max_c"),
                    condition_code=int(raw.get("condition_code", 0)),
                    condition_zh=raw.get("condition_zh", "加载中"),
                    icon_key=raw.get("icon_key", "partly_cloudy"),
                    location_source=raw.get("location_source", ""),
                    updated_at=float(raw.get("updated_at", 0.0)),
                )
            except Exception:
                pass
        return WeatherInfo()

    def _save_cache(self, info: WeatherInfo) -> None:
        try:
            cp = _cache_path()
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text(
                json.dumps(info.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def configure(
        self,
        city: str = "",
        lat: Optional[float] = None,
        lon: Optional[float] = None,
    ) -> None:
        with self._lock:
            changed = (
                city.strip() != self._city_override
                or lat != self._lat_override
                or lon != self._lon_override
            )
            self._city_override = city.strip()
            self._lat_override = lat
            self._lon_override = lon
        if changed:
            self._wake.set()

    def get(self) -> WeatherInfo:
        with self._lock:
            return WeatherInfo(**self._info.to_dict())

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="weather-service", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def refresh_once(self) -> WeatherInfo:
        """Fetch weather: Manual override -> Windows native GPS -> IP fallback."""
        with self._lock:
            city_req = self._city_override
            lat = self._lat_override
            lon = self._lon_override

        city_name = city_req
        loc_src = "manual"

        if lat is not None and lon is not None:
            if not city_name:
                city_name = self._reverse_geocode(lat, lon) or "自定义坐标"
        elif city_req:
            geo = self._geocode_city(city_req)
            if geo:
                city_name, lat, lon = geo
        else:
            gps = self._geolocate_windows_gps()
            if gps:
                city_name, lat, lon = gps
                loc_src = "gps"
            else:
                ip_geo = self._geolocate_ip()
                if ip_geo:
                    city_name, lat, lon = ip_geo
                    loc_src = "ip"

        if lat is not None and lon is not None:
            fetched = self._fetch_open_meteo(city_name or "本地", lat, lon, location_source=loc_src)
            if fetched:
                with self._lock:
                    self._info = fetched
                    self._save_cache(fetched)
                return fetched

        fetched = self._fetch_wttr(city_req, location_source=loc_src)
        if fetched:
            with self._lock:
                self._info = fetched
                self._save_cache(fetched)
            return fetched

        return self.get()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh_once()
            except Exception as exc:
                log.debug("Weather refresh error: %s", exc)
            self._wake.wait(timeout=self._refresh_interval_s)
            self._wake.clear()

    def _geolocate_windows_gps(self) -> Optional[tuple[str, float, float]]:
        """Query OS native Location / GPS sensor (Windows GeoCoordinateWatcher or macOS CoreLocation)."""
        if sys.platform == "darwin":
            return self._geolocate_macos_gps()
        if os.name != "nt":
            return None
        ps_script = (
            "Add-Type -AssemblyName System.Device; "
            "$w = New-Object System.Device.Location.GeoCoordinateWatcher; "
            "$w.Start(); "
            "for ($i = 0; $i -lt 20; $i++) { "
            "  if (-not $w.Position.Location.IsUnknown) { break }; "
            "  if ($w.Permission -eq 'Denied') { break }; "
            "  Start-Sleep -Milliseconds 200 "
            "}; "
            "if (-not $w.Position.Location.IsUnknown) { "
            "  Write-Output \"$($w.Position.Location.Latitude),$($w.Position.Location.Longitude)\" "
            "}; "
            "$w.Stop()"
        )
        try:
            out = subprocess.check_output(
                ["powershell.exe", "-NoProfile", "-Command", ps_script],
                text=True,
                creationflags=0x08000000,
                timeout=8,
            ).strip()
            if "," not in out:
                return None
            parts = out.splitlines()[-1].split(",")
            lat = float(parts[0].strip())
            lon = float(parts[1].strip())
            city = self._reverse_geocode(lat, lon) or f"{lat:.2f}, {lon:.2f}"
            log.info("Windows GPS 定位成功: %s (%.4f, %.4f)", city, lat, lon)
            return city, lat, lon
        except Exception as exc:
            log.debug("Windows GPS unavailable: %s", exc)
            return None

    def _geolocate_macos_gps(self) -> Optional[tuple[str, float, float]]:
        """Query macOS CoreLocation if CoreLocationCLI is installed."""
        for cli in ("CoreLocationCLI", "/opt/homebrew/bin/CoreLocationCLI", "/usr/local/bin/CoreLocationCLI"):
            try:
                out = subprocess.check_output(
                    [cli, "-format", "%latitude,%longitude", "-once"],
                    text=True,
                    timeout=6,
                ).strip()
                if "," in out:
                    lat_s, lon_s = out.split(",", 1)
                    lat, lon = float(lat_s), float(lon_s)
                    city = self._reverse_geocode(lat, lon) or f"{lat:.2f}, {lon:.2f}"
                    log.info("macOS CoreLocation 定位成功: %s (%.4f, %.4f)", city, lat, lon)
                    return city, lat, lon
            except Exception:
                continue
        return None

    def _reverse_geocode(self, lat: float, lon: float) -> Optional[str]:
        try:
            url = (
                "https://api.bigdatacloud.net/data/reverse-geocode-client"
                f"?latitude={lat:.5f}&longitude={lon:.5f}&localityLanguage=zh"
            )
            d = _http_json(url, timeout=5.0)
            city = str(d.get("city") or "").strip()
            loc = str(d.get("locality") or "").strip()
            if city and loc and loc != city:
                return f"{city} · {loc}"
            if city or loc:
                return city or loc
        except Exception:
            pass
        try:
            url = (
                "https://nominatim.openstreetmap.org/reverse"
                f"?format=json&lat={lat:.5f}&lon={lon:.5f}&accept-language=zh-CN"
            )
            d = _http_json(url, timeout=5.0)
            addr = d.get("address") or {}
            city = addr.get("city") or addr.get("town") or addr.get("state")
            if city:
                return str(city)
        except Exception:
            pass
        return None

    def _geolocate_ip(self) -> Optional[tuple[str, float, float]]:
        try:
            d = _http_json("https://ipwho.is/", timeout=5.0)
            if d.get("success") and "latitude" in d and "longitude" in d:
                raw_city = str(d.get("city") or d.get("region") or "本地")
                city = _CITY_ZH_FALLBACK.get(raw_city, raw_city)
                log.info("IP 定位成功 (ipwho.is): %s", city)
                return city, float(d["latitude"]), float(d["longitude"])
        except Exception:
            pass
        try:
            d = _http_json("http://ip-api.com/json/?lang=zh-CN", timeout=5.0)
            if d.get("status") == "success" and "lat" in d and "lon" in d:
                city = str(d.get("city") or d.get("regionName") or "本地")
                log.info("IP 定位成功 (ip-api): %s", city)
                return city, float(d["lat"]), float(d["lon"])
        except Exception:
            pass
        try:
            d = _http_json("https://get.geojs.io/v1/ip/geo.json", timeout=5.0)
            if "latitude" in d and "longitude" in d:
                raw_city = str(d.get("city") or d.get("region") or "本地")
                city = _CITY_ZH_FALLBACK.get(raw_city, raw_city)
                log.info("IP 定位成功 (geojs): %s", city)
                return city, float(d["latitude"]), float(d["longitude"])
        except Exception:
            pass
        try:
            d = _http_json("https://ipinfo.io/json", timeout=5.0)
            loc = str(d.get("loc", "")).split(",")
            if len(loc) == 2:
                raw_city = str(d.get("city") or "本地")
                city = _CITY_ZH_FALLBACK.get(raw_city, raw_city)
                log.info("IP 定位成功 (ipinfo): %s", city)
                return city, float(loc[0]), float(loc[1])
        except Exception:
            pass
        try:
            d = _http_json("https://whois.pconline.com.cn/ipJson.jsp?json=true", timeout=5.0)
            city_raw = str(d.get("city") or d.get("pro") or "").strip()
            if city_raw:
                geo = self._geocode_city(city_raw)
                if geo:
                    log.info("IP 定位成功 (pconline): %s", geo[0])
                    return geo
        except Exception:
            pass
        log.warning("所有 IP/GPS 定位均失败，将尝试 wttr.in 或使用缓存")
        return None

    def _geocode_city(self, city: str) -> Optional[tuple[str, float, float]]:
        try:
            url = (
                "https://geocoding-api.open-meteo.com/v1/search"
                f"?name={quote(city)}&count=1&language=zh&format=json"
            )
            d = _http_json(url, timeout=5.0)
            results = d.get("results") or []
            if results:
                r = results[0]
                return (
                    str(r.get("name") or city),
                    float(r["latitude"]),
                    float(r["longitude"]),
                )
        except Exception:
            pass
        return None

    def _fetch_open_meteo(
        self, city: str, lat: float, lon: float, location_source: str = ""
    ) -> Optional[WeatherInfo]:
        try:
            url = (
                "https://api.open-meteo.com/v1/forecast"
                f"?latitude={lat:.4f}&longitude={lon:.4f}"
                "&current=temperature_2m,apparent_temperature,weather_code,is_day"
                "&daily=temperature_2m_max,temperature_2m_min"
                "&timezone=auto&forecast_days=1"
            )
            d = _http_json(url, timeout=6.0)
            cur = d.get("current") or {}
            daily = d.get("daily") or {}
            code = int(cur.get("weather_code", 0))
            is_day = bool(cur.get("is_day", 1))
            zh, icon = map_wmo(code, is_day=is_day)
            t_min = None
            t_max = None
            mins = daily.get("temperature_2m_min") or []
            maxs = daily.get("temperature_2m_max") or []
            if mins:
                t_min = float(mins[0])
            if maxs:
                t_max = float(maxs[0])
            return WeatherInfo(
                city=_CITY_ZH_FALLBACK.get(city, city),
                temp_c=float(cur["temperature_2m"]) if "temperature_2m" in cur else None,
                feels_like_c=(
                    float(cur["apparent_temperature"])
                    if "apparent_temperature" in cur
                    else None
                ),
                temp_min_c=t_min,
                temp_max_c=t_max,
                condition_code=code,
                condition_zh=zh,
                icon_key=icon,
                location_source=location_source,
                updated_at=time.time(),
            )
        except Exception as exc:
            log.debug("Open-Meteo error: %s", exc)
            return None

    def _fetch_wttr(
        self, city_req: str, location_source: str = ""
    ) -> Optional[WeatherInfo]:
        try:
            target = quote(city_req) if city_req else ""
            d = _http_json(f"https://wttr.in/{target}?format=j1&lang=zh", timeout=6.0)
            cur = (d.get("current_condition") or [{}])[0]
            area = (d.get("nearest_area") or [{}])[0]
            w0 = (d.get("weather") or [{}])[0]
            raw_city = ((area.get("areaName") or [{}])[0]).get("value") or city_req or "本地"
            city = _CITY_ZH_FALLBACK.get(raw_city, raw_city)
            desc = (
                ((cur.get("lang_zh") or [{}])[0]).get("value")
                or ((cur.get("weatherDesc") or [{}])[0]).get("value")
                or "多云"
            )
            icon = "partly_cloudy"
            if "晴" in desc:
                icon = "sun" if 6 <= datetime.now().hour < 19 else "night_clear"
            elif "雷" in desc:
                icon = "storm"
            elif "雨" in desc:
                icon = "rain"
            elif "雪" in desc:
                icon = "snow"
            elif "雾" in desc or "霾" in desc:
                icon = "fog"
            elif "阴" in desc or "云" in desc:
                icon = "cloudy"
            return WeatherInfo(
                city=city,
                temp_c=float(cur["temp_C"]) if "temp_C" in cur else None,
                feels_like_c=float(cur["FeelsLikeC"]) if "FeelsLikeC" in cur else None,
                temp_min_c=float(w0["mintempC"]) if "mintempC" in w0 else None,
                temp_max_c=float(w0["maxtempC"]) if "maxtempC" in w0 else None,
                condition_code=int(cur.get("weatherCode", 0)),
                condition_zh=desc[:8],
                icon_key=icon,
                location_source=location_source,
                updated_at=time.time(),
            )
        except Exception:
            return None
