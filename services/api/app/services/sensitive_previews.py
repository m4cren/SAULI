"""Claimant-safe physical hints for identity documents; never expose source pixels."""

import base64
import io
import logging
import time
from collections import OrderedDict

from PIL import Image, ImageOps, UnidentifiedImageError
from starlette.concurrency import run_in_threadpool

log = logging.getLogger("sauli.sensitive_previews")
PREVIEW_CACHE: OrderedDict[str, tuple[float, str]] = OrderedDict()
PREVIEW_CACHE_LIMIT = 128
PREVIEW_CACHE_TTL_SECONDS = 300
COLORS = frozenset({"black", "white", "gray", "grey", "blue", "red", "green", "yellow",
                    "orange", "purple", "pink", "brown", "beige", "silver", "gold"})
KINDS = frozenset({"school ID", "driver's license", "government ID", "passport", "bank card",
                   "identification card", "sensitive document"})
CONDITIONS = frozenset({"new", "good", "fair", "poor"})
MATERIALS = frozenset({"plastic", "paper", "cardstock", "metal", "leather"})


def public_kind(row: dict) -> str:
    kind = row.get("document_kind")
    return kind if kind in KINDS else "sensitive document"


def physical_description(row: dict) -> str:
    kind = public_kind(row)
    colors = physical_colors(row)[:2]
    color = " and ".join(colors)
    materials = row.get("materials") or row.get("material") or []
    material = next((value.lower() for value in materials
                     if isinstance(value, str) and value.lower() in MATERIALS), None)
    condition = row.get("condition")
    heading = " ".join(part for part in (color, material, kind) if part)
    parts = [heading[:1].upper() + heading[1:]]
    if condition in CONDITIONS:
        parts.append(f"{condition} condition")
    return "; ".join(parts) + ". Identifying text and faces are hidden."


def physical_colors(row: dict) -> list[str]:
    return [color.lower() for color in (row.get("colors") or [])
            if isinstance(color, str) and color.lower() in COLORS]


def pixelated_preview(data: bytes) -> str | None:
    """Reduce to 12x8 color blocks, strip metadata, and bound response size."""
    if len(data) > 12_000_000:
        return None
    try:
        with Image.open(io.BytesIO(data)) as original:
            original.verify()
        with Image.open(io.BytesIO(data)) as original:
            if original.width * original.height > 24_000_000:
                return None
            image = ImageOps.exif_transpose(original).convert("RGB")
            image = image.resize((12, 8), Image.Resampling.BOX)
            image = image.resize((360, 240), Image.Resampling.NEAREST)
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=65, optimize=True)
        return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode("ascii")
    except (OSError, ValueError, UnidentifiedImageError):
        return None


async def claimant_preview(repo, path: str | None) -> str | None:
    if not path or not hasattr(repo, "download"):
        return None
    bucket = getattr(getattr(repo, "settings", None), "supabase_storage_bucket", None)
    key = f"{bucket}:{path}" if isinstance(bucket, str) else None
    if key is not None:
        cached = PREVIEW_CACHE.get(key)
        if cached and time.monotonic() - cached[0] < PREVIEW_CACHE_TTL_SECONDS:
            PREVIEW_CACHE.move_to_end(key)
            return cached[1]
    try:
        data = await repo.download(path)
        preview = await run_in_threadpool(pixelated_preview, data)
        if key is not None and preview is not None:
            PREVIEW_CACHE[key] = (time.monotonic(), preview)
            PREVIEW_CACHE.move_to_end(key)
            while len(PREVIEW_CACHE) > PREVIEW_CACHE_LIMIT:
                PREVIEW_CACHE.popitem(last=False)
        return preview
    except Exception:
        log.warning("Redacted preview unavailable", exc_info=True)
        return None
