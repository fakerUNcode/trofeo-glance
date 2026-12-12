"""PetDex & custom animated sprite engine (default: 佐仓双叶 Futaba Sakura spritesheet-3)."""
from __future__ import annotations

import base64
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

    im = Image.open(img_path)
    if getattr(im, "is_animated", False) and im.n_frames > 1:
        seq = [fr.convert("RGBA") for fr in ImageSequence.Iterator(im)]
        return LoadedPet(
            pet_id=pet_id,
            display_name=str(meta.get("displayName") or pet_id),
            description=str(meta.get("description") or ""),
            cols=len(seq),
            rows=1,
            frames=[seq],
            fps=8.0,
        )

    rgba = im.convert("RGBA")
    cols = int(meta.get("cols") or 0)
    rows = int(meta.get("rows") or 0)
    if cols <= 0 or rows <= 0:
        cols, rows = _detect_grid_runs(rgba.getchannel("A"))
    grid = _slice_spritesheet(rgba, cols, rows)
    return LoadedPet(
        pet_id=pet_id,
        display_name=str(meta.get("displayName") or pet_id),
        description=str(meta.get("description") or ""),
        cols=cols,
        rows=len(grid),
        frames=grid,
        fps=7.0,
    )


class PetEngine:
    """Manages built-in Futaba Sakura pet + user-imported PetDex / GIF / PNG pets."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cache: dict[str, LoadedPet] = {}
        self._scaled_cache: dict[tuple[str, int, int, int], Image.Image] = {}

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

    def get_frame(
        self,
        pet_id: str,
        status: AgentStatus,
        now_ts: float,
        target_height: int,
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
        row_frames = pet.frames[row_idx]
        col_idx = int(now_ts * pet.fps) % len(row_frames)

        key = (pet.pet_id, row_idx, col_idx, target_height)
        with self._lock:
            cached = self._scaled_cache.get(key)
            if cached is not None:
                return cached

        raw = row_frames[col_idx]
        bbox = raw.getbbox()
        cropped = raw.crop(bbox) if bbox else raw
        cw, ch = cropped.size
        if ch <= 0:
            return None
        new_h = max(24, target_height)
        new_w = max(24, int(round(cw * (new_h / ch))))
        resized = cropped.resize((new_w, new_h), Image.Resampling.LANCZOS)

        with self._lock:
            if len(self._scaled_cache) > 400:
                self._scaled_cache.clear()
            self._scaled_cache[key] = resized
        return resized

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
            self._scaled_cache.clear()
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
