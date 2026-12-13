"""PetDex & custom animated sprite engine (default: 佐仓双叶 Futaba Sakura spritesheet-3)."""
from __future__ import annotations

import base64
from bisect import bisect_right
from dataclasses import dataclass
import io
import json
import os
from pathlib import Path
import re
import sys
import threading
from typing import Any, Optional
from urllib.request import Request, urlopen
import zipfile

import numpy as np
from PIL import Image, ImageSequence

from .config import get_app_data_dir
from .models import AgentStatus


def _bundled_assets_root() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "trofeo_glance" / "assets"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent / "assets"


def _custom_pets_root() -> Path:
    p = get_app_data_dir() / "custom_pets"
    p.mkdir(parents=True, exist_ok=True)
    return p


@dataclass
class LoadedPet:
    pet_id: str
    display_name: str
    description: str
    cols: int
    rows: int
    frames: list[list[Image.Image]]  # [row][col] cropped transparent frames
    fps: float = 6.0
    frame_durs: Optional[list[float]] = None


def _detect_grid_runs(alpha: Image.Image) -> tuple[int, int]:
    """Infer spritesheet (cols, rows) via alpha projection; defaults to 8x9 for PetDex."""
    w, h = alpha.size
    px = alpha.load()
    col_sums = [sum(1 for y in range(0, h, 2) if px[x, y] > 12) for x in range(w)]
    row_sums = [sum(1 for x in range(0, w, 2) if px[x, y] > 12) for y in range(h)]

    def count_runs(arr: list[int]) -> int:
        runs = 0
        in_r = False
        for v in arr:
            if v > 0 and not in_r:
                in_r = True
                runs += 1
            elif v == 0:
                in_r = False
        return runs

    c = count_runs(col_sums)
    r = count_runs(row_sums)
    if 2 <= c <= 16 and 1 <= r <= 16 and w % c == 0 and h % r == 0:
        return c, r
    if w == 1536 and h == 1872:
        return 8, 9
    return max(1, c if c else 1), max(1, r if r else 1)


def _slice_spritesheet(sheet: Image.Image, cols: int, rows: int) -> list[list[Image.Image]]:
    w, h = sheet.size
    cw = w // cols
    ch = h // rows
    grid: list[list[Image.Image]] = []
    for r in range(rows):
        row_frames: list[Image.Image] = []
        for c in range(cols):
            cell = sheet.crop((c * cw, r * ch, (c + 1) * cw, (r + 1) * ch))
            # Skip completely empty trailing cells
            bbox = cell.getbbox()
            if bbox is not None:
                row_frames.append(cell)
        if row_frames:
            grid.append(row_frames)
    return grid or [[sheet]]


def _load_pet_from_dir(pet_id: str, folder: Path) -> Optional[LoadedPet]:
    if not folder.exists():
        return None
    meta: dict[str, Any] = {}
    meta_file = folder / "pet.json"
    if meta_file.exists():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            meta = {}

    sprite_name = str(meta.get("spritesheetPath") or "")
    candidates = [folder / sprite_name] if sprite_name else []
    candidates.extend(
        [
            folder / "spritesheet.webp",
            folder / "spritesheet.png",
            folder / "sprite.webp",
            folder / "sprite.png",
            folder / "pet.gif",
        ]
    )
    img_path = next((p for p in candidates if p.is_file()), None)
    if img_path is None:
        for p in folder.iterdir():
            if p.suffix.lower() in (".webp", ".png", ".gif"):
                img_path = p
                break
    if img_path is None:
        return None

    with Image.open(img_path) as im:
        if getattr(im, "is_animated", False) and im.n_frames > 1:
            seq: list[Image.Image] = []
            durs: list[float] = []
            for fr in ImageSequence.Iterator(im):
                seq.append(fr.convert("RGBA"))
                dur_ms = float(fr.info.get("duration") or im.info.get("duration") or 0)
                durs.append(max(0.016, dur_ms / 1000.0) if dur_ms > 0 else 0.125)
            avg_dur = max(0.016, sum(durs) / max(1, len(durs)))
            return LoadedPet(
                pet_id=pet_id,
                display_name=str(meta.get("displayName") or pet_id),
                description=str(meta.get("description") or ""),
                cols=len(seq),
                rows=1,
                frames=[seq],
                fps=1.0 / avg_dur,
                frame_durs=durs,
            )

        rgba = im.convert("RGBA")
        cols = int(meta.get("cols") or 0)
        rows = int(meta.get("rows") or 0)
        if cols <= 0 or rows <= 0:
            cols, rows = _detect_grid_runs(rgba.getchannel("A"))
        grid = _slice_spritesheet(rgba, cols, rows)
        try:
            meta_fps = max(1.0, min(30.0, float(meta.get("fps") or 4.0)))
        except (TypeError, ValueError):
            meta_fps = 4.0
        return LoadedPet(
            pet_id=pet_id,
            display_name=str(meta.get("displayName") or pet_id),
            description=str(meta.get("description") or ""),
            cols=cols,
            rows=len(grid),
            frames=grid,
            fps=meta_fps,
        )


def _compute_row_union_bbox(frames: list[Image.Image]) -> Optional[tuple[int, int, int, int]]:
    xs0: list[int] = []
    ys0: list[int] = []
    xs1: list[int] = []
    ys1: list[int] = []
    w0, h0 = frames[0].size
    for fr in frames:
        bb = fr.getbbox()
        if bb:
            xs0.append(bb[0])
            ys0.append(bb[1])
            xs1.append(bb[2])
            ys1.append(bb[3])
    if not xs0:
        return None
    return (
        max(0, min(xs0) - 2),
        max(0, min(ys0) - 2),
        min(w0, max(xs1) + 2),
        min(h0, max(ys1) + 2),
    )


def _blend_premultiplied(a_arr: np.ndarray, b_arr: np.ndarray, t: float) -> Image.Image:
    aa = a_arr[:, :, 3:4].astype(np.float32) / 255.0
    ab = b_arr[:, :, 3:4].astype(np.float32) / 255.0
    pa = a_arr[:, :, :3].astype(np.float32) * aa
    pb = b_arr[:, :, :3].astype(np.float32) * ab
    p_mix = pa * (1.0 - t) + pb * t
    a_mix = aa * (1.0 - t) + ab * t
    safe_a = np.maximum(a_mix, 1e-4)
    rgb = np.where(a_mix > 0.004, np.clip(p_mix / safe_a, 0.0, 255.0), 0.0)
    out = np.empty_like(a_arr)
    out[:, :, :3] = rgb.astype(np.uint8)
    out[:, :, 3] = np.clip(a_mix[:, :, 0] * 255.0, 0.0, 255.0).astype(np.uint8)
    return Image.fromarray(out, mode="RGBA")


def _interpolate_pair_optical_flow(
    a_img: Image.Image, b_img: Image.Image, sub_steps: int
) -> list[Image.Image]:
    """Generate sub_steps frames from a_img towards b_img using bidirectional optical flow."""
    if sub_steps <= 1:
        return [a_img]
    a_arr = np.asarray(a_img, dtype=np.uint8)
    b_arr = np.asarray(b_img, dtype=np.uint8)
    if a_arr.shape != b_arr.shape:
        return [a_img] + [_blend_premultiplied(a_arr, a_arr, 0.0) for _ in range(sub_steps - 1)]

    out: list[Image.Image] = [a_img]
    try:
        import cv2  # type: ignore
    except Exception:
        for s in range(1, sub_steps):
            out.append(_blend_premultiplied(a_arr, b_arr, s / float(sub_steps)))
        return out

    h, w = a_arr.shape[:2]
    ga = cv2.cvtColor(a_arr, cv2.COLOR_RGBA2GRAY)
    gb = cv2.cvtColor(b_arr, cv2.COLOR_RGBA2GRAY)
    ga = ((ga.astype(np.uint16) * a_arr[:, :, 3]) // 255).astype(np.uint8)
    gb = ((gb.astype(np.uint16) * b_arr[:, :, 3]) // 255).astype(np.uint8)

    flow_ab = cv2.calcOpticalFlowFarneback(ga, gb, None, 0.5, 3, 13, 3, 5, 1.15, 0)
    flow_ba = cv2.calcOpticalFlowFarneback(gb, ga, None, 0.5, 3, 13, 3, 5, 1.15, 0)

    max_flow = max(8.0, min(24.0, 0.22 * max(w, h)))
    np.clip(flow_ab, -max_flow, max_flow, out=flow_ab)
    np.clip(flow_ba, -max_flow, max_flow, out=flow_ba)

    # Premultiply alpha before warping to avoid dark halo artifacts on transparent edges
    pre_a = np.empty((h, w, 4), dtype=np.float32)
    pre_b = np.empty((h, w, 4), dtype=np.float32)
    aa = a_arr[:, :, 3].astype(np.float32) / 255.0
    ab = b_arr[:, :, 3].astype(np.float32) / 255.0
    pre_a[:, :, :3] = a_arr[:, :, :3].astype(np.float32) * aa[:, :, None]
    pre_a[:, :, 3] = a_arr[:, :, 3].astype(np.float32)
    pre_b[:, :, :3] = b_arr[:, :, :3].astype(np.float32) * ab[:, :, None]
    pre_b[:, :, 3] = b_arr[:, :, 3].astype(np.float32)

    grid_x, grid_y = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    for s in range(1, sub_steps):
        t = s / float(sub_steps)
        wa = cv2.remap(
            pre_a,
            grid_x - flow_ab[:, :, 0] * t,
            grid_y - flow_ab[:, :, 1] * t,
            cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=(0.0, 0.0, 0.0, 0.0),
        )
        wb = cv2.remap(
            pre_b,
            grid_x - flow_ba[:, :, 0] * (1.0 - t),
            grid_y - flow_ba[:, :, 1] * (1.0 - t),
            cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=(0.0, 0.0, 0.0, 0.0),
        )
        mix = wa * (1.0 - t) + wb * t
        a_out = mix[:, :, 3:4]
        a_norm = np.maximum(a_out / 255.0, 1e-4)
        rgb = np.where(a_out > 1.0, np.clip(mix[:, :, :3] / a_norm, 0.0, 255.0), 0.0)
        rgba = np.empty((h, w, 4), dtype=np.uint8)
        rgba[:, :, :3] = rgb.astype(np.uint8)
        rgba[:, :, 3] = np.clip(a_out[:, :, 0], 0.0, 255.0).astype(np.uint8)
        out.append(Image.fromarray(rgba, mode="RGBA"))
    return out


class PetEngine:
    """Manages built-in Futaba Sakura pet + user-imported PetDex / GIF / PNG pets."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cache: dict[str, LoadedPet] = {}
        self._row_seq_cache: dict[tuple[str, int, int, bool], tuple[list[Image.Image], list[float], float]] = {}

    def list_pets(self) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        builtin_dir = _bundled_assets_root() / "pets"
        for root in (builtin_dir, _custom_pets_root()):
            if not root.exists():
                continue
            for sub in sorted(root.iterdir()):
                if not sub.is_dir():
                    continue
                pet = self.load_pet(sub.name)
                if pet:
                    out.append(
                        {
                            "pet_id": pet.pet_id,
                            "display_name": pet.display_name,
                            "description": pet.description,
                            "builtin": str(root == builtin_dir),
                        }
                    )
        return out

    def load_pet(self, pet_id: str) -> Optional[LoadedPet]:
        with self._lock:
            if pet_id in self._cache:
                return self._cache[pet_id]
            for root in (_custom_pets_root(), _bundled_assets_root() / "pets"):
                pet = _load_pet_from_dir(pet_id, root / pet_id)
                if pet is not None:
                    self._cache[pet_id] = pet
                    return pet
            # Fallback to default_futaba
            if pet_id != "default_futaba":
                return self.load_pet("default_futaba")
            return None

    def _get_row_sequence(
        self, pet: LoadedPet, row_idx: int, target_height: int, smooth: bool
    ) -> tuple[list[Image.Image], list[float], float]:
        """Return (frames, cumulative_end_times, total_duration) for a sprite row."""
        new_h = max(24, int(target_height))
        key = (pet.pet_id, row_idx, new_h, bool(smooth))
        with self._lock:
            cached = self._row_seq_cache.get(key)
            if cached is not None:
                return cached

        raw_row = pet.frames[row_idx]
        ubox = _compute_row_union_bbox(raw_row)
        keyframes: list[Image.Image] = []
        for raw in raw_row:
            cropped = raw.crop(ubox) if ubox else raw
            cw, ch = cropped.size
            if ch <= 0:
                continue
            new_w = max(24, int(round(cw * (new_h / ch))))
            keyframes.append(cropped.resize((new_w, new_h), Image.Resampling.LANCZOS))

        if not keyframes:
            return [], [], 1.0

        n_kf = len(keyframes)
        if pet.frame_durs and len(pet.frame_durs) == n_kf:
            kf_durs = [max(0.016, float(d)) for d in pet.frame_durs]
        else:
            step_dur = 1.0 / max(1.0, float(pet.fps))
            kf_durs = [step_dur] * n_kf

        seq_frames: list[Image.Image] = []
        cum_times: list[float] = []
        acc = 0.0
        if smooth and n_kf > 1:
            for i in range(n_kf):
                d = kf_durs[i]
                sub_steps = max(1, min(15, int(round(d * 60.0))))
                pair_frames = _interpolate_pair_optical_flow(
                    keyframes[i], keyframes[(i + 1) % n_kf], sub_steps
                )
                sub_d = d / float(len(pair_frames))
                for fr in pair_frames:
                    acc += sub_d
                    seq_frames.append(fr)
                    cum_times.append(acc)
        else:
            for i, fr in enumerate(keyframes):
                acc += kf_durs[i]
                seq_frames.append(fr)
                cum_times.append(acc)

        total_dur = max(0.016, acc)
        res = (seq_frames, cum_times, total_dur)
        with self._lock:
            if len(self._row_seq_cache) >= 16:
                self._row_seq_cache.pop(next(iter(self._row_seq_cache)))
            self._row_seq_cache[key] = res
        return res

    def get_frame(
        self,
        pet_id: str,
        status: AgentStatus,
        now_ts: float,
        target_height: int,
        smooth: bool = True,
    ) -> Optional[Image.Image]:
        pet = self.load_pet(pet_id)
        if pet is None or not pet.frames:
            return None

        # Map agent status to sprite animation row gracefully
        row_pref = {
            AgentStatus.IDLE: 0,
            AgentStatus.WORKING: 1,
            AgentStatus.DONE: 2,
            AgentStatus.NEEDS_APPROVAL: 3,
            AgentStatus.NEEDS_INPUT: 3,
            AgentStatus.ERROR: 4,
            AgentStatus.STALE: 0,
        }.get(status, 0)
        row_idx = row_pref % len(pet.frames)
        seq_frames, cum_times, total_dur = self._get_row_sequence(
            pet, row_idx, target_height, smooth
        )
        if not seq_frames:
            return None
        if len(seq_frames) == 1:
            return seq_frames[0]
        t = (now_ts % total_dur) if now_ts >= 0 else 0.0
        idx = bisect_right(cum_times, t)
        if idx >= len(seq_frames):
            idx = len(seq_frames) - 1
        return seq_frames[idx]

    def import_pet_bytes(self, filename: str, raw_bytes: bytes, display_name: str = "") -> dict[str, str]:
        """Foolproof importer for .zip (PetDex), .webp, .png, or .gif."""
        safe_id = re.sub(r"[^a-z0-9_]", "_", Path(filename).stem.lower()).strip("_") or "custom_pet"
        dest = _custom_pets_root() / safe_id
        dest.mkdir(parents=True, exist_ok=True)

        low = filename.lower()
        if low.endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                zf.extractall(dest)
        else:
            ext = Path(low).suffix if Path(low).suffix in (".webp", ".png", ".gif") else ".png"
            (dest / f"spritesheet{ext}").write_bytes(raw_bytes)
            meta = {
                "id": safe_id,
                "displayName": display_name or Path(filename).stem,
                "description": "用户自定义导入宠物",
                "spritesheetPath": f"spritesheet{ext}",
            }
            (dest / "pet.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

        with self._lock:
            self._cache.pop(safe_id, None)
            self._row_seq_cache.clear()
        loaded = self.load_pet(safe_id)
        if loaded is None:
            raise ValueError("未能识别有效的宠物精灵图或动图文件")
        return {"pet_id": loaded.pet_id, "display_name": loaded.display_name}

    def import_from_petdex_url(self, url: str) -> dict[str, str]:
        """Download directly from a PetDex page URL or direct asset URL."""
        u = url.strip()
        if not u.startswith(("http://", "https://")):
            raise ValueError("请输入有效的 http(s):// 链接")
        req = Request(u, headers={"User-Agent": "TrofeoGlance/2.0"})
        body = urlopen(req, timeout=15).read()
        if u.lower().endswith((".zip", ".webp", ".png", ".gif")):
            fname = u.split("?")[0].rsplit("/", 1)[-1]
            return self.import_pet_bytes(fname, body)

        html = body.decode("utf-8", errors="ignore")
        m_zip = re.search(r"https?://assets\.petdex\.dev/pets/[^\"'\\]+/zip\.zip", html)
        if m_zip:
            zurl = m_zip.group(0)
            zdata = urlopen(Request(zurl, headers={"User-Agent": "TrofeoGlance/2.0"}), timeout=20).read()
            slug = u.rstrip("/").rsplit("/", 1)[-1]
            return self.import_pet_bytes(f"{slug}.zip", zdata)
        m_img = re.search(r"https?://assets\.petdex\.dev/pets/[^\"'\\]+/sprite\.(?:webp|png|gif)", html)
        if m_img:
            iurl = m_img.group(0)
            idata = urlopen(Request(iurl, headers={"User-Agent": "TrofeoGlance/2.0"}), timeout=20).read()
            slug = u.rstrip("/").rsplit("/", 1)[-1]
            ext = iurl.rsplit(".", 1)[-1]
            return self.import_pet_bytes(f"{slug}.{ext}", idata)
        raise ValueError("未能从该网页解析出 PetDex 精灵包，请尝试直接上传 .zip 或 .webp/.gif 文件")

    def get_preview_data_url(self, pet_id: str, status: AgentStatus = AgentStatus.WORKING) -> str:
        im = self.get_frame(pet_id, status, now_ts=0.3, target_height=96)
        if im is None:
            return ""
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
