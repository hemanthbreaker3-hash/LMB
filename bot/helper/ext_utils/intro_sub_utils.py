from asyncio import create_subprocess_exec
from asyncio.subprocess import PIPE
from contextlib import suppress
import json
import math
import os
from os import path as ospath, walk
import random
import re
import subprocess
import tempfile

from PIL import Image, ImageDraw, ImageEnhance, ImageFont
from aiofiles.os import path as aiopath, remove, makedirs
from aioshutil import move
import numpy as np

from ... import LOGGER, task_dict, task_dict_lock
from ...core.config_manager import BinConfig, Config
from ...core.cpu import ffmpeg_layout
from ..ext_utils.bot_lock import ff_lock
from ..ext_utils.bot_utils import sync_to_async
from ..ext_utils.files_utils import get_path_size, is_archive, is_archive_split
from ..ext_utils.media_utils import (
    FFMpeg,
    download_image_thumb,
    get_document_type,
    get_media_info,
    get_streams,
)
from ..mirror_leech_utils.status_utils.ffmpeg_status import FFmpegStatus

MIN_INTRO_DURATION = 1
MAX_INTRO_DURATION = 60
DEFAULT_INTRO_DURATION = 5

INTRO_ANIMATIONS = [
    "None",
    "Appear",
    "Fade",
    "Fly In",
    "Float In",
    "Split",
    "Wipe",
    "Shape",
    "Wheel",
    "Random Bars",
    "Grow & Turn",
    "Zoom",
    "Swivel",
    "Bounce",
]

INTRO_TRANSITIONS = [
    "None",
    "Cut",
    "Fade",
    "Push",
    "Wipe",
    "Split",
    "Reveal",
    "Random Bars",
    "Shape",
    "Uncover",
    "Cover",
    "Flash",
]

INTRO_POSITIONS = [
    "Top-Left",
    "Top-Center",
    "Top-Right",
    "Center-Left",
    "Center",
    "Center-Right",
    "Bottom-Left",
    "Bottom-Center",
    "Bottom-Right",
]

UNICODE_FONT_STYLES = {
    "normal": "Normal (As Typed)",
    "bold": "𝐁𝐨𝐥𝐝",
    "italic": "𝐼𝑡𝑎𝑙𝑖𝑐",
    "underline": "U̲n̲d̲e̲r̲l̲i̲n̲e̲",
    "bold_italic": "𝑩𝒐𝒍𝒅 𝑰𝒕𝒂𝒍𝒊𝒄",
    "bold_underline": "𝐁̲𝐨̲𝐥̲𝐝̲ ̲𝐔̲𝐧̲𝐝̲𝐞̲𝐫̲𝐥̲𝐢̲𝐧̲𝐞̲",
    "italic_underline": "𝐼̲𝑡̲𝑎̲𝑙̲𝑖̲𝑐̲ ̲𝑈̲𝑛̲𝑑̲𝑒̲𝑟̲𝑙̲𝑖̲𝑛̲𝑒̲",
    "bold_italic_underline": "𝑩̲𝒐̲𝒍̲𝒅̲ ̲𝑰̲𝒕̲𝒂̲𝒍̲𝒊̲𝒄̲ ̲𝑼̲𝒏̲𝒅̲𝒆̲𝒓̲𝒍̲𝒊̲𝒏̲𝒆̲",
    "sans_bold": "𝗦𝗮𝗻𝘀 𝗕𝗼𝗹𝗱",
    "monospace": "𝙼𝚘𝚗𝚘𝚜𝚙𝚊𝚌𝚎",
    "script": "𝒮𝒸𝓇𝒾𝓅𝓉",
    "double_struck": "𝔻𝕠𝕦𝕓𝕝𝕖 𝕊𝕥𝕣𝕦𝕔𝕜",
    "small_caps": "Sᴍᴀʟʟ Cᴀᴘs",
    "circled": "Ⓒⓘⓡⓒⓛⓔⓓ",
}


def apply_unicode_font_style(text: str, style: str) -> str:
    """Transform ASCII alphanumeric characters into the selected Unicode font style while preserving all symbols/Unicode."""
    if not text or not style or style == "normal":
        return text

    has_underline = style in ("underline", "bold_underline", "italic_underline", "bold_italic_underline")
    base_style = style.replace("_underline", "") if has_underline and style != "underline" else ("normal" if style == "underline" else style)
    if has_underline:
        base_out = apply_unicode_font_style(text, base_style)
        return "".join(f"{ch}\u0332" if ch not in ("\n", "\r") else ch for ch in base_out)

    small_caps_map = str.maketrans(
        "abcdefghijklmnopqrstuvwxyz",
        "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢ",
    )
    if style == "small_caps":
        return text.translate(small_caps_map)

    ranges = {
        "bold": (0x1D400, 0x1D41A, 0x1D7CE),
        "italic": (0x1D434, 0x1D44E, None),
        "bold_italic": (0x1D468, 0x1D482, None),
        "sans_bold": (0x1D5D4, 0x1D5EE, 0x1D7EC),
        "monospace": (0x1D670, 0x1D68A, 0x1D7F6),
        "script": (0x1D4D0, 0x1D4EA, None),
        "double_struck": (0x1D538, 0x1D552, 0x1D7D8),
    }
    if style == "circled":
        out = []
        for ch in text:
            o = ord(ch)
            if 65 <= o <= 90:
                out.append(chr(0x24B6 + (o - 65)))
            elif 97 <= o <= 122:
                out.append(chr(0x24D0 + (o - 97)))
            elif 49 <= o <= 57:
                out.append(chr(0x2460 + (o - 49)))
            elif o == 48:
                out.append(chr(0x24EA))
            else:
                out.append(ch)
        return "".join(out)

    if style not in ranges:
        return text

    up_base, low_base, dig_base = ranges[style]
    out = []
    for ch in text:
        o = ord(ch)
        if 65 <= o <= 90:
            out.append(chr(up_base + (o - 65)))
        elif 97 <= o <= 122:
            if style == "italic" and ch == "h":
                out.append("\u210e")
            else:
                out.append(chr(low_base + (o - 97)))
        elif dig_base is not None and 48 <= o <= 57:
            out.append(chr(dig_base + (o - 48)))
        else:
            out.append(ch)
    return "".join(out)


def validate_intro_duration(raw_value):
    """Validate that the Intro Subtitle duration is strictly an integer from 1 to 60 seconds."""
    if isinstance(raw_value, bool) or raw_value is None:
        return None
    s = str(raw_value).strip().lower()
    for suffix in ("seconds", "second", "secs", "sec", "s"):
        if s.endswith(suffix):
            s = s[: -len(suffix)].strip()
            break
    if not s or not s.lstrip("+-").isdigit():
        return None
    try:
        val = int(s)
    except ValueError:
        return None
    if val < MIN_INTRO_DURATION or val > MAX_INTRO_DURATION:
        return None
    return val


def normalize_animation_name(name):
    if not name:
        return "None"
    s = str(name).strip()
    for anim in INTRO_ANIMATIONS:
        if anim.casefold() == s.casefold():
            return anim
    return "None"


def normalize_transition_name(name):
    if not name:
        return "None"
    s = str(name).strip()
    for trans in INTRO_TRANSITIONS:
        if trans.casefold() == s.casefold():
            return trans
    return "None"


def normalize_position_name(pos, default="Bottom-Center"):
    if not pos:
        return default
    s = str(pos).strip()
    for p in INTRO_POSITIONS:
        if p.casefold() == s.casefold():
            return p
    return default


def _select_font_for_text(text: str, size: int):
    """Pick the best installed TrueType/OpenType font capable of rendering the Unicode text."""
    has_telugu = any(0x0C00 <= ord(c) <= 0x0C7F for c in text)
    has_tamil = any(0x0B80 <= ord(c) <= 0x0BFF for c in text)
    has_devanagari = any(0x0900 <= ord(c) <= 0x097F for c in text)
    has_malayalam = any(0x0D00 <= ord(c) <= 0x0D7F for c in text)
    has_kannada = any(0x0C80 <= ord(c) <= 0x0CFF for c in text)
    has_bengali = any(0x0980 <= ord(c) <= 0x09FF for c in text)
    has_arabic = any(0x0600 <= ord(c) <= 0x06FF for c in text)
    has_hebrew = any(0x0590 <= ord(c) <= 0x05FF for c in text)
    has_cjk = any(0x3000 <= ord(c) <= 0x9FFF or 0xAC00 <= ord(c) <= 0xD7AF for c in text)
    has_math_or_sym = any(ord(c) > 0x2000 for c in text)

    candidates = []
    if has_telugu:
        candidates += [
            "/usr/share/fonts/truetype/noto/NotoSansTelugu-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansTelugu-Regular.ttf",
            "/usr/share/fonts/truetype/noto/NotoSerifTelugu-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSerifTelugu-Regular.ttf",
        ]
    if has_tamil:
        candidates += [
            "/usr/share/fonts/truetype/noto/NotoSansTamil-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansTamil-Regular.ttf",
        ]
    if has_devanagari:
        candidates += [
            "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
        ]
    if has_malayalam:
        candidates += [
            "/usr/share/fonts/truetype/noto/NotoSansMalayalam-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSerifMalayalam-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSerifMalayalam-Regular.ttf",
        ]
    if has_kannada:
        candidates += [
            "/usr/share/fonts/truetype/noto/NotoSansKannada-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansKannada-Regular.ttf",
        ]
    if has_bengali:
        candidates += [
            "/usr/share/fonts/truetype/noto/NotoSansBengali-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansBengali-Regular.ttf",
        ]
    if has_arabic:
        candidates += [
            "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf",
        ]
    if has_hebrew:
        candidates += [
            "/usr/share/fonts/truetype/noto/NotoSerifHebrew-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansHebrew-Bold.ttf",
        ]
    if has_cjk:
        candidates += [
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
        ]
    if has_math_or_sym:
        candidates += [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansMath-Regular.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansSymbols2-Regular.ttf",
            "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
        ]

    candidates += [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        if ospath.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _compute_anchor_xy(pos_name: str, canvas_w: int, canvas_h: int, item_w: int, item_h: int, margin_x: int = 36, margin_y: int = 36):
    pos_name = normalize_position_name(pos_name)
    if "Left" in pos_name:
        x = margin_x
    elif "Right" in pos_name:
        x = max(margin_x, canvas_w - item_w - margin_x)
    else:
        x = (canvas_w - item_w) // 2

    if "Top" in pos_name:
        y = margin_y
    elif "Bottom" in pos_name:
        y = max(margin_y, canvas_h - item_h - margin_y)
    else:
        y = (canvas_h - item_h) // 2

    return int(x), int(y)


def _render_text_element(text: str, canvas_w: int, canvas_h: int) -> Image.Image | None:
    if not text or not str(text).strip():
        return None
    text = str(text).strip()
    font_size = max(22, min(72, int(canvas_h * 0.052)))
    font = _select_font_for_text(text, font_size)

    # Wrap long lines to fit within 86% of canvas width
    max_text_w = int(canvas_w * 0.86)
    dummy = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    d_draw = ImageDraw.Draw(dummy)

    wrapped_lines = []
    for raw_line in text.splitlines():
        raw_line = raw_line.strip()
        if not raw_line:
            wrapped_lines.append("")
            continue
        words = raw_line.split(" ")
        cur = words[0]
        for w in words[1:]:
            test = f"{cur} {w}"
            bbox = d_draw.textbbox((0, 0), test, font=font)
            if (bbox[2] - bbox[0]) <= max_text_w:
                cur = test
            else:
                wrapped_lines.append(cur)
                cur = w
        wrapped_lines.append(cur)

    final_text = "\n".join(wrapped_lines)
    stroke_w = max(2, font_size // 14)
    bbox = d_draw.multiline_textbbox((0, 0), final_text, font=font, stroke_width=stroke_w, align="center", spacing=6)
    tw = max(1, int(round(bbox[2] - bbox[0])))
    th = max(1, int(round(bbox[3] - bbox[1])))

    pad_x = max(18, font_size // 2)
    pad_y = max(12, font_size // 3)
    box_w = min(canvas_w, tw + pad_x * 2)
    box_h = min(canvas_h, th + pad_y * 2)

    elem = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(elem)

    # Semi-transparent rounded pill backdrop for crisp legibility
    radius = min(18, box_h // 3)
    draw.rounded_rectangle(
        [0, 0, box_w - 1, box_h - 1],
        radius=radius,
        fill=(12, 14, 20, 155),
        outline=(255, 255, 255, 55),
        width=1,
    )

    tx = int(round(pad_x - bbox[0]))
    ty = int(round(pad_y - bbox[1]))
    # Drop shadow
    draw.multiline_text(
        (tx + 2, ty + 2),
        final_text,
        font=font,
        fill=(0, 0, 0, 210),
        align="center",
        spacing=6,
    )
    # Crisp foreground text with dark stroke
    draw.multiline_text(
        (tx, ty),
        final_text,
        font=font,
        fill=(255, 255, 255, 255),
        stroke_width=stroke_w,
        stroke_fill=(0, 0, 0, 245),
        align="center",
        spacing=6,
    )
    return elem


def _render_image_element(image_path: str, canvas_w: int, canvas_h: int) -> Image.Image | None:
    if not image_path or not ospath.exists(image_path):
        return None
    try:
        with Image.open(image_path) as src:
            img = src.convert("RGBA")
            max_w = max(96, int(canvas_w * 0.24))
            max_h = max(96, int(canvas_h * 0.24))
            resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
            img.thumbnail((max_w, max_h), resample)
            return img.copy()
    except Exception as e:
        LOGGER.warning(f"Failed to load Intro Subtitle image {image_path}: {e}")
        return None


def _compose_static_elements(
    canvas_w: int,
    canvas_h: int,
    text_elem: Image.Image | None,
    text_pos: str,
    img_elem: Image.Image | None,
    img_pos: str,
) -> Image.Image:
    """Compose the full-resolution static RGBA overlay frame with Text and Image at their configured positions."""
    canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    margin_x = max(24, int(canvas_w * 0.035))
    margin_y = max(24, int(canvas_h * 0.045))

    img_box = None
    if img_elem is not None:
        ix, iy = _compute_anchor_xy(img_pos, canvas_w, canvas_h, img_elem.width, img_elem.height, margin_x, margin_y)
        canvas.alpha_composite(img_elem, (ix, iy))
        img_box = (ix, iy, ix + img_elem.width, iy + img_elem.height)

    if text_elem is not None:
        tx, ty = _compute_anchor_xy(text_pos, canvas_w, canvas_h, text_elem.width, text_elem.height, margin_x, margin_y)
        # If both Image and Text share the exact same position, stack Text cleanly below/above Image
        if img_box is not None and normalize_position_name(text_pos) == normalize_position_name(img_pos):
            if "Bottom" in normalize_position_name(text_pos):
                ty = max(margin_y, img_box[1] - text_elem.height - 12)
            else:
                ty = min(canvas_h - text_elem.height - margin_y, img_box[3] + 12)
        canvas.alpha_composite(text_elem, (tx, ty))

    return canvas


def _apply_powerpoint_animation_frame(base_canvas: Image.Image, anim_name: str, progress: float) -> Image.Image:
    """Render a single frame at normalized entrance progress in [0.0, 1.0] for any of the 14 PowerPoint animations."""
    anim = normalize_animation_name(anim_name)
    p = max(0.0, min(1.0, float(progress)))
    if anim in ("None", "Appear") or p >= 0.999:
        return base_canvas

    w, h = base_canvas.size
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    if anim == "Fade":
        alpha = base_canvas.getchannel("A").point(lambda a: int(a * p))
        res = base_canvas.copy()
        res.putalpha(alpha)
        return res

    if anim == "Fly In":
        # Ease-out fly in from bottom
        ease = 1.0 - (1.0 - p) ** 3
        dy = int((1.0 - ease) * (h * 0.45))
        out.alpha_composite(base_canvas, (0, dy))
        return out

    if anim == "Float In":
        ease = 1.0 - (1.0 - p) ** 2
        dy = int((1.0 - ease) * (h * 0.14))
        temp = base_canvas.copy()
        alpha = temp.getchannel("A").point(lambda a: int(a * ease))
        temp.putalpha(alpha)
        out.alpha_composite(temp, (0, dy))
        return out

    if anim == "Split":
        # Horizontal outward split from center
        half_w = int((w / 2.0) * p)
        cx = w // 2
        left = max(0, cx - half_w)
        right = min(w, cx + half_w)
        if right > left:
            cropped = base_canvas.crop((left, 0, right, h))
            out.alpha_composite(cropped, (left, 0))
        return out

    if anim == "Wipe":
        # Left-to-right wipe
        vis_w = max(1, int(w * p))
        cropped = base_canvas.crop((0, 0, vis_w, h))
        out.alpha_composite(cropped, (0, 0))
        return out

    if anim == "Shape":
        # Circular/elliptical iris expanding from center
        mask = Image.new("L", (w, h), 0)
        mdraw = ImageDraw.Draw(mask)
        max_rx = int(math.hypot(w / 2.0, h / 2.0) * p)
        max_ry = int(math.hypot(w / 2.0, h / 2.0) * p)
        cx, cy = w // 2, h // 2
        if max_rx > 0 and max_ry > 0:
            mdraw.ellipse([cx - max_rx, cy - max_ry, cx + max_rx, cy + max_ry], fill=255)
        res = base_canvas.copy()
        orig_a = np.array(res.getchannel("A"), dtype=np.uint16)
        mask_a = np.array(mask, dtype=np.uint16)
        combined = ((orig_a * mask_a) // 255).astype(np.uint8)
        res.putalpha(Image.fromarray(combined, mode="L"))
        return res

    if anim == "Wheel":
        # Clockwise radial pieslice sweep from top (PowerPoint 1-spoke Wheel)
        mask = Image.new("L", (w, h), 0)
        mdraw = ImageDraw.Draw(mask)
        r = int(math.hypot(w, h))
        cx, cy = w // 2, h // 2
        end_angle = -90.0 + 360.0 * p
        mdraw.pieslice([cx - r, cy - r, cx + r, cy + r], start=-90.0, end=end_angle, fill=255)
        res = base_canvas.copy()
        orig_a = np.array(res.getchannel("A"), dtype=np.uint16)
        mask_a = np.array(mask, dtype=np.uint16)
        combined = ((orig_a * mask_a) // 255).astype(np.uint8)
        res.putalpha(Image.fromarray(combined, mode="L"))
        return res

    if anim == "Random Bars":
        num_bars = 24
        rng = random.Random(42)
        order = list(range(num_bars))
        rng.shuffle(order)
        active = set(order[: max(1, int(round(num_bars * p)))])
        bar_h = max(1, h // num_bars)
        mask = Image.new("L", (w, h), 0)
        mdraw = ImageDraw.Draw(mask)
        for idx in active:
            y0 = idx * bar_h
            y1 = h if idx == num_bars - 1 else min(h, (idx + 1) * bar_h)
            mdraw.rectangle([0, y0, w, y1], fill=255)
        res = base_canvas.copy()
        orig_a = np.array(res.getchannel("A"), dtype=np.uint16)
        mask_a = np.array(mask, dtype=np.uint16)
        combined = ((orig_a * mask_a) // 255).astype(np.uint8)
        res.putalpha(Image.fromarray(combined, mode="L"))
        return res

    if anim == "Grow & Turn":
        scale = max(0.1, 0.2 + 0.8 * p)
        angle = (1.0 - p) * -90.0
        resample = Image.Resampling.BICUBIC if hasattr(Image, "Resampling") else Image.BICUBIC
        sw, sh = max(1, int(w * scale)), max(1, int(h * scale))
        scaled = base_canvas.resize((sw, sh), resample)
        rotated = scaled.rotate(angle, resample=resample, expand=False)
        alpha = rotated.getchannel("A").point(lambda a: int(a * p))
        rotated.putalpha(alpha)
        ox = (w - sw) // 2
        oy = (h - sh) // 2
        out.alpha_composite(rotated, (ox, oy))
        return out

    if anim == "Zoom":
        scale = max(0.08, p)
        resample = Image.Resampling.BICUBIC if hasattr(Image, "Resampling") else Image.BICUBIC
        sw, sh = max(1, int(w * scale)), max(1, int(h * scale))
        scaled = base_canvas.resize((sw, sh), resample)
        ox = (w - sw) // 2
        oy = (h - sh) // 2
        out.alpha_composite(scaled, (ox, oy))
        return out

    if anim == "Swivel":
        # Horizontal 3D swivel (width oscillates via |cos| while settling to 1.0)
        horiz_scale = max(0.06, abs(math.cos((1.0 - p) * math.pi * 1.5)) * (0.35 + 0.65 * p))
        resample = Image.Resampling.BICUBIC if hasattr(Image, "Resampling") else Image.BICUBIC
        sw = max(1, int(w * horiz_scale))
        scaled = base_canvas.resize((sw, h), resample)
        ox = (w - sw) // 2
        out.alpha_composite(scaled, (ox, 0))
        return out

    if anim == "Bounce":
        # Damped bounce curve
        decay = (1.0 - p) ** 2
        bounce_offset = int(-abs(math.cos(p * math.pi * 3.5)) * (h * 0.28) * decay)
        out.alpha_composite(base_canvas, (0, bounce_offset))
        return out

    return base_canvas


def _apply_powerpoint_transition_frame(base_canvas: Image.Image, trans_name: str, progress: float) -> Image.Image:
    """Render a single frame at normalized exit transition progress in [0.0, 1.0] for any of the 12 PowerPoint transitions."""
    trans = normalize_transition_name(trans_name)
    p = max(0.0, min(1.0, float(progress)))
    rem = 1.0 - p
    if trans in ("None", "Cut") or p <= 0.001:
        return base_canvas

    w, h = base_canvas.size
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    if trans == "Fade":
        alpha = base_canvas.getchannel("A").point(lambda a: int(a * rem))
        res = base_canvas.copy()
        res.putalpha(alpha)
        return res

    if trans == "Push":
        # Pushes upward off-screen
        dy = -int(p * h * 0.45)
        out.alpha_composite(base_canvas, (0, dy))
        return out

    if trans == "Wipe":
        vis_w = max(1, int(w * rem))
        cropped = base_canvas.crop((0, 0, vis_w, h))
        out.alpha_composite(cropped, (0, 0))
        return out

    if trans == "Split":
        half_w = int((w / 2.0) * rem)
        cx = w // 2
        left = max(0, cx - half_w)
        right = min(w, cx + half_w)
        if right > left:
            cropped = base_canvas.crop((left, 0, right, h))
            out.alpha_composite(cropped, (left, 0))
        return out

    if trans == "Reveal":
        # Smooth slide-right + dissolve reveal
        dx = int(p * (w * 0.18))
        res = base_canvas.copy()
        alpha = res.getchannel("A").point(lambda a: int(a * (rem ** 1.5)))
        res.putalpha(alpha)
        out.alpha_composite(res, (dx, 0))
        return out

    if trans == "Random Bars":
        num_bars = 24
        rng = random.Random(99)
        order = list(range(num_bars))
        rng.shuffle(order)
        active = set(order[: max(0, int(round(num_bars * rem)))])
        bar_h = max(1, h // num_bars)
        mask = Image.new("L", (w, h), 0)
        mdraw = ImageDraw.Draw(mask)
        for idx in active:
            y0 = idx * bar_h
            y1 = h if idx == num_bars - 1 else min(h, (idx + 1) * bar_h)
            mdraw.rectangle([0, y0, w, y1], fill=255)
        res = base_canvas.copy()
        orig_a = np.array(res.getchannel("A"), dtype=np.uint16)
        mask_a = np.array(mask, dtype=np.uint16)
        combined = ((orig_a * mask_a) // 255).astype(np.uint8)
        res.putalpha(Image.fromarray(combined, mode="L"))
        return res

    if trans == "Shape":
        mask = Image.new("L", (w, h), 0)
        mdraw = ImageDraw.Draw(mask)
        max_r = int(math.hypot(w / 2.0, h / 2.0) * rem)
        cx, cy = w // 2, h // 2
        if max_r > 0:
            mdraw.ellipse([cx - max_r, cy - max_r, cx + max_r, cy + max_r], fill=255)
        res = base_canvas.copy()
        orig_a = np.array(res.getchannel("A"), dtype=np.uint16)
        mask_a = np.array(mask, dtype=np.uint16)
        combined = ((orig_a * mask_a) // 255).astype(np.uint8)
        res.putalpha(Image.fromarray(combined, mode="L"))
        return res

    if trans == "Uncover":
        # Slides diagonally up-left to uncover video
        dx = -int(p * (w * 0.35))
        dy = -int(p * (h * 0.25))
        out.alpha_composite(base_canvas, (dx, dy))
        return out

    if trans == "Cover":
        # Slides down-right while fading out
        dx = int(p * (w * 0.35))
        dy = int(p * (h * 0.25))
        res = base_canvas.copy()
        alpha = res.getchannel("A").point(lambda a: int(a * rem))
        res.putalpha(alpha)
        out.alpha_composite(res, (dx, dy))
        return out

    if trans == "Flash":
        # Camera flash burst at start of transition followed by quick fade
        res = base_canvas.copy()
        if p < 0.35:
            enhancer = ImageEnhance.Brightness(res)
            res = enhancer.enhance(1.0 + (1.0 - p / 0.35) * 2.5)
        alpha = res.getchannel("A").point(lambda a: int(a * rem))
        res.putalpha(alpha)
        return res

    return base_canvas


def _build_intro_overlay_mov_sync(
    output_mov: str,
    canvas_w: int,
    canvas_h: int,
    duration: int,
    text: str,
    text_pos: str,
    image_path: str,
    img_pos: str,
    animation: str,
    transition: str,
) -> bool:
    """Generate a transparent RGBA QuickTime RLE (.mov) overlay clip of `duration` seconds."""
    text_elem = _render_text_element(text, canvas_w, canvas_h) if text else None
    img_elem = _render_image_element(image_path, canvas_w, canvas_h) if image_path else None
    if text_elem is None and img_elem is None:
        return False

    base_canvas = _compose_static_elements(
        canvas_w, canvas_h, text_elem, text_pos, img_elem, img_pos
    )
    static_bytes = base_canvas.tobytes()

    fps = 15
    total_frames = max(fps, int(duration) * fps)
    anim = normalize_animation_name(animation)
    trans = normalize_transition_name(transition)

    # Keep entrance and exit ranges disjoint, including very short (1–2s) intros.
    # Previously both effects could claim all frames on a 1-second intro, causing
    # the exit transition to be skipped completely.
    anim_frames = min(fps, max(1, total_frames // 3)) if anim not in ("None", "Appear") else 0
    trans_frames = min(fps, max(1, total_frames // 3)) if trans not in ("None", "Cut") else 0
    if anim_frames + trans_frames > total_frames:
        overflow = anim_frames + trans_frames - total_frames
        reduce_trans = min(overflow, trans_frames)
        trans_frames -= reduce_trans
        overflow -= reduce_trans
        anim_frames = max(0, anim_frames - overflow)

    cmd = [
        BinConfig.FFMPEG_NAME,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgba",
        "-s",
        f"{canvas_w}x{canvas_h}",
        "-r",
        str(fps),
        "-i",
        "pipe:0",
        "-c:v",
        "qtrle",
        output_mov,
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for idx in range(total_frames):
            if idx < anim_frames:
                prog = (idx + 1) / float(anim_frames)
                frame_img = _apply_powerpoint_animation_frame(base_canvas, anim, prog)
                proc.stdin.write(frame_img.tobytes())
            elif idx >= total_frames - trans_frames and trans_frames > 0:
                t_idx = idx - (total_frames - trans_frames)
                prog = (t_idx + 1) / float(trans_frames)
                frame_img = _apply_powerpoint_transition_frame(base_canvas, trans, prog)
                proc.stdin.write(frame_img.tobytes())
            else:
                proc.stdin.write(static_bytes)
        proc.stdin.close()
        proc.wait(timeout=120)
        return proc.returncode == 0 and ospath.exists(output_mov) and ospath.getsize(output_mov) > 0
    except Exception as e:
        LOGGER.error(f"Failed generating Intro Subtitle overlay clip: {e}")
        with suppress(Exception):
            proc.kill()
        return False


def _build_intro_ass_subtitle(
    ass_path: str,
    canvas_w: int,
    canvas_h: int,
    duration: int,
    text: str,
    text_pos: str,
    animation: str,
    transition: str,
) -> bool:
    """Write an ASS subtitle file with position & animation override tags for the 0..duration intro window."""
    if not text or not str(text).strip():
        return False

    pos_align_map = {
        "Top-Left": (7, 40, 40),
        "Top-Center": (8, canvas_w // 2, 40),
        "Top-Right": (9, canvas_w - 40, 40),
        "Center-Left": (4, 40, canvas_h // 2),
        "Center": (5, canvas_w // 2, canvas_h // 2),
        "Center-Right": (6, canvas_w - 40, canvas_h // 2),
        "Bottom-Left": (1, 40, canvas_h - 45),
        "Bottom-Center": (2, canvas_w // 2, canvas_h - 45),
        "Bottom-Right": (3, canvas_w - 40, canvas_h - 45),
    }
    an, px, py = pos_align_map.get(normalize_position_name(text_pos), (2, canvas_w // 2, canvas_h - 45))

    anim = normalize_animation_name(animation)
    trans = normalize_transition_name(transition)

    fade_in_ms = 650 if anim in ("Fade", "Float In", "Zoom", "Grow & Turn") else 0
    fade_out_ms = 650 if trans in ("Fade", "Reveal", "Cover", "Flash") else 0

    tags = [f"\\an{an}"]
    if anim in ("Fly In", "Float In", "Bounce"):
        start_y = min(canvas_h + 60, py + 120)
        tags.append(f"\\move({px},{start_y},{px},{py},0,700)")
    else:
        tags.append(f"\\pos({px},{py})")

    if fade_in_ms or fade_out_ms:
        tags.append(f"\\fad({fade_in_ms},{fade_out_ms})")
    if anim in ("Zoom", "Grow & Turn"):
        tags.append("\\fscx25\\fscy25\\t(0,650,\\fscx100\\fscy100)")

    mins, secs = divmod(int(duration), 60)
    end_ts = f"0:{mins:02d}:{secs:02d}.00"
    clean_text = str(text).strip().replace("\r\n", "\n").replace("\n", "\\N")
    font_size = max(24, min(64, int(canvas_h * 0.05)))

    ass_content = f"""[Script Info]
Title: Intro Subtitle
ScriptType: v4.00+
PlayResX: {canvas_w}
PlayResY: {canvas_h}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: IntroSub,DejaVu Sans,{font_size},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,3,2,{an},30,30,30,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,{end_ts},IntroSub,,0,0,0,,{{{"".join(tags)}}}{clean_text}
"""
    try:
        with open(ass_path, "w", encoding="utf-8") as f:
            f.write(ass_content)
        return True
    except Exception as e:
        LOGGER.warning(f"Failed writing ASS subtitle file: {e}")
        return False


def _video_dimensions_and_codec(streams):
    width, height = 1280, 720
    v_codec = "h264"
    for st in streams or []:
        if st.get("codec_type") == "video" and not (st.get("disposition") or {}).get("attached_pic", 0):
            w = int(st.get("width") or 0)
            h = int(st.get("height") or 0)
            if w > 0 and h > 0:
                # Ensure even dimensions for yuv420p encoders
                width = w - (w % 2)
                height = h - (h % 2)
            v_codec = str(st.get("codec_name") or "h264").lower()
            break
    return max(160, width), max(120, height), v_codec


def _video_encoder_args_for_ext(ext: str):
    ext_l = (ext or ".mkv").lower()
    if ext_l == ".webm":
        return ["-c:v:0", "libvpx-vp9", "-crf", "30", "-b:v", "0", "-deadline", "realtime", "-cpu-used", "5"]
    if ext_l == ".wmv":
        return ["-c:v:0", "wmv2", "-b:v", "2500k"]
    if ext_l == ".avi":
        return ["-c:v:0", "libx264", "-preset", "superfast", "-crf", "23"]
    return ["-c:v:0", "libx264", "-preset", "superfast", "-crf", "23", "-pix_fmt", "yuv420p"]


_CREDIT_CUE_RE = re.compile(
    r"(?i)(?:\b(?:en|de)coded\s*by\b|\b(?:ripped|subbed|uploaded|synced|translated|provided|presented|edited|muxed|timed|typeset|brought\s+to\s+you)\s*by\b|\b(?:join|follow|visit|subscribe)\b.{0,30}(?:@|t\.me/|https?://|discord))"
)
_INTRO_PROMO_RE = re.compile(r"(?i)(?:@[A-Za-z0-9_]{3,}|https?://\S+|t\.me/\S+|www\.\S+)")


def _parse_ass_seconds(ts: str) -> float:
    try:
        parts = ts.strip().split(":")
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    except Exception:
        pass
    return 9999.0


def _parse_srt_seconds(ts: str) -> float:
    try:
        parts = ts.strip().replace(",", ".").split(":")
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    except Exception:
        pass
    return 9999.0


def _is_intro_credit_cue(raw_text: str, start_sec: float) -> bool:
    plain = re.sub(r"\{[^}]*\}|<[^>]+>", "", str(raw_text or ""))
    plain = plain.replace("\\N", " ").replace("\\n", " ").strip()
    if not plain:
        return False
    if _CREDIT_CUE_RE.search(plain):
        return True
    if start_sec <= 25.0 and _INTRO_PROMO_RE.search(plain):
        return True
    return False


def _build_intro_srt_subtitle(srt_path: str, duration: int, text: str) -> bool:
    if not text or not str(text).strip():
        return False
    mins, secs = divmod(int(duration), 60)
    hrs, mins = divmod(mins, 60)
    end_ts = f"{hrs:02d}:{mins:02d}:{secs:02d},000"
    clean_text = str(text).strip().replace("\r\n", "\n")
    try:
        with open(srt_path, "w", encoding="utf-8") as f:
            f.write(f"1\n00:00:00,000 --> {end_ts}\n{clean_text}\n\n")
        return True
    except Exception as e:
        LOGGER.warning(f"Failed writing SRT subtitle file: {e}")
        return False


def _prepend_cue_to_existing_ass(ass_path: str, canvas_w: int, canvas_h: int, duration: int, text: str, text_pos: str, animation: str, transition: str) -> bool:
    try:
        content = open(ass_path, "r", encoding="utf-8", errors="replace").read().lstrip("\ufeff").replace("\x00", "")
        # Use the ASS file's actual PlayResX/PlayResY (ASS spec defaults to 384x288 if omitted)
        # so \pos() and font size always land inside the visible frame!
        m_rx = re.search(r"(?im)^PlayResX\s*:\s*(\d+)", content)
        m_ry = re.search(r"(?im)^PlayResY\s*:\s*(\d+)", content)
        ass_w = int(m_rx.group(1)) if m_rx and int(m_rx.group(1)) > 0 else 384
        ass_h = int(m_ry.group(1)) if m_ry and int(m_ry.group(1)) > 0 else 288
        mx = max(10, int(ass_w * 0.03))
        my = max(10, int(ass_h * 0.045))
        pos_align_map = {
            "Top-Left": (7, mx, my),
            "Top-Center": (8, ass_w // 2, my),
            "Top-Right": (9, ass_w - mx, my),
            "Center-Left": (4, mx, ass_h // 2),
            "Center": (5, ass_w // 2, ass_h // 2),
            "Center-Right": (6, ass_w - mx, ass_h // 2),
            "Bottom-Left": (1, mx, ass_h - my),
            "Bottom-Center": (2, ass_w // 2, ass_h - my),
            "Bottom-Right": (3, ass_w - mx, ass_h - my),
        }
        an, px, py = pos_align_map.get(normalize_position_name(text_pos), (2, ass_w // 2, ass_h - my))
        anim = normalize_animation_name(animation)
        trans = normalize_transition_name(transition)
        fade_in_ms = 650 if anim in ("Fade", "Float In", "Zoom", "Grow & Turn") else 0
        fade_out_ms = 650 if trans in ("Fade", "Reveal", "Cover", "Flash") else 0
        tags = [f"\\an{an}", f"\\pos({px},{py})"]
        if fade_in_ms or fade_out_ms:
            tags.append(f"\\fad({fade_in_ms},{fade_out_ms})")
        mins, secs = divmod(int(duration), 60)
        hrs, mins = divmod(mins, 60)
        end_ts = f"{hrs}:{mins:02d}:{secs:02d}.00"
        clean_text = str(text).strip().replace("\r\n", "\n").replace("\n", "\\N")
        font_size = max(14, min(72, int(ass_h * 0.055)))
        outline_w = max(1, round(font_size / 18, 1))
        margin_px = max(10, int(ass_h * 0.03))
        style_line = f"Style: IntroSub,sans-serif,{font_size},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,{outline_w},1,{an},{margin_px},{margin_px},{margin_px},1"
        dialogue_line = f"Dialogue: 10,0:00:00.00,{end_ts},IntroSub,,0,0,0,,{{{''.join(tags)}}}{clean_text}"

        low_content = content.lower()
        if "style: introsub," not in low_content:
            if "[v4+ styles]" in low_content or "[v4 styles]" in low_content:
                lines = content.splitlines()
                out_lines = []
                in_styles = False
                inserted_style = False
                for ln in lines:
                    out_lines.append(ln)
                    s = ln.strip().lower()
                    if s in ("[v4+ styles]", "[v4 styles]"):
                        in_styles = True
                    elif in_styles and not inserted_style and s.startswith("format:"):
                        out_lines.append(style_line)
                        inserted_style = True
                if not inserted_style:
                    out_lines.append(style_line)
                content = "\n".join(out_lines)
            else:
                styles_block = (
                    "\n[V4+ Styles]\n"
                    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                    f"{style_line}\n"
                )
                if "[events]" in low_content:
                    content = re.sub(r"(?i)(?=\[events\])", styles_block + "\n", content, count=1)
                else:
                    content = content + styles_block

        lines = content.splitlines()
        out_lines = []
        in_events = False
        seen_events_hdr = False
        seen_events_fmt = False
        inserted_dlg = False
        start_col = 1
        text_col = 9
        total_cols = 10
        for ln in lines:
            s = ln.strip()
            sl = s.lower()
            if sl == "[events]":
                if seen_events_hdr:
                    continue
                seen_events_hdr = True
                in_events = True
                out_lines.append(ln)
                continue
            if in_events and sl.startswith("format:"):
                if seen_events_fmt:
                    continue
                seen_events_fmt = True
                fmt_cols = [c.strip().lower() for c in s[7:].split(",") if c.strip()]
                if fmt_cols:
                    total_cols = len(fmt_cols)
                    if "start" in fmt_cols:
                        start_col = fmt_cols.index("start")
                    if "text" in fmt_cols:
                        text_col = fmt_cols.index("text")
                out_lines.append(ln)
                if not inserted_dlg:
                    out_lines.append(dialogue_line)
                    inserted_dlg = True
                continue
            if in_events and sl.startswith("dialogue:"):
                parts = ln.split(",", total_cols - 1)
                if len(parts) > max(start_col, text_col):
                    start_sec = _parse_ass_seconds(parts[start_col])
                    if _is_intro_credit_cue(parts[text_col], start_sec):
                        continue
            out_lines.append(ln)

        if not seen_events_hdr:
            out_lines.append("")
            out_lines.append("[Events]")
            out_lines.append("Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text")
        if not inserted_dlg:
            out_lines.append(dialogue_line)
        with open(ass_path, "w", encoding="utf-8") as f:
            f.write("\n".join(out_lines) + "\n")
        return True
    except Exception as e:
        LOGGER.warning(f"Failed prepending intro cue to ASS: {e}")
        return False


def _prepend_cue_to_existing_vtt(vtt_path: str, duration: int, text: str) -> bool:
    try:
        orig = open(vtt_path, "r", encoding="utf-8", errors="replace").read().lstrip("\ufeff").replace("\x00", "")
        blocks = re.split(r"\r?\n\s*\r?\n", orig.strip())
        kept_blocks = []
        for blk in blocks:
            blk_lines = [l for l in blk.splitlines() if l.strip()]
            if not blk_lines:
                continue
            if blk_lines[0].strip().upper().startswith("WEBVTT"):
                continue
            ts_idx = 1 if (len(blk_lines) >= 2 and "-->" in blk_lines[1]) else (0 if "-->" in blk_lines[0] else -1)
            if ts_idx >= 0:
                start_ts = blk_lines[ts_idx].split("-->", 1)[0].strip()
                body = "\n".join(blk_lines[ts_idx + 1:])
                if _is_intro_credit_cue(body, _parse_srt_seconds(start_ts)):
                    continue
                kept_blocks.append((blk_lines[ts_idx], body))
        mins, secs = divmod(int(duration), 60)
        hrs, mins = divmod(mins, 60)
        end_ts = f"{hrs:02d}:{mins:02d}:{secs:02d}.000"
        clean_text = str(text).strip().replace("\r\n", "\n")
        all_cues = [(f"00:00:00.000 --> {end_ts}", clean_text)] + kept_blocks
        rendered = "WEBVTT\n\n" + "\n\n".join(f"{ts}\n{body}" for ts, body in all_cues) + "\n"
        with open(vtt_path, "w", encoding="utf-8") as f:
            f.write(rendered)
        return True
    except Exception as e:
        LOGGER.warning(f"Failed prepending intro cue to VTT: {e}")
        return False


def _prepend_cue_to_existing_srt(srt_path: str, duration: int, text: str) -> bool:
    try:
        orig = open(srt_path, "r", encoding="utf-8", errors="replace").read().lstrip("\ufeff").replace("\x00", "")
        blocks = re.split(r"\r?\n\s*\r?\n", orig.strip())
        kept_blocks = []
        for blk in blocks:
            blk_lines = [l for l in blk.splitlines() if l.strip()]
            if not blk_lines:
                continue
            ts_idx = 1 if (len(blk_lines) >= 2 and "-->" in blk_lines[1]) else (0 if "-->" in blk_lines[0] else -1)
            if ts_idx >= 0:
                start_ts = blk_lines[ts_idx].split("-->", 1)[0].strip()
                body = "\n".join(blk_lines[ts_idx + 1:])
                if _is_intro_credit_cue(body, _parse_srt_seconds(start_ts)):
                    continue
                kept_blocks.append((blk_lines[ts_idx], body))
        mins, secs = divmod(int(duration), 60)
        hrs, mins = divmod(mins, 60)
        end_ts = f"{hrs:02d}:{mins:02d}:{secs:02d},000"
        clean_text = str(text).strip().replace("\r\n", "\n")
        all_cues = [(f"00:00:00,000 --> {end_ts}", clean_text)] + kept_blocks
        rendered = "\n\n".join(f"{idx}\n{ts}\n{body}" for idx, (ts, body) in enumerate(all_cues, 1)) + "\n"
        with open(srt_path, "w", encoding="utf-8") as f:
            f.write(rendered)
        return True
    except Exception as e:
        LOGGER.warning(f"Failed prepending intro cue to SRT: {e}")
        return False


async def _apply_intro_to_single_video(
    listener,
    ffmpeg: FFMpeg,
    file_path: str,
    duration: int,
    text: str,
    text_pos: str,
    image_path: str,
    img_pos: str,
    animation: str,
    transition: str,
    full_duration: bool = False,
) -> bool:
    streams = await get_streams(file_path)
    if not streams:
        return False

    has_video = any(
        st.get("codec_type") == "video" and not (st.get("disposition") or {}).get("attached_pic", 0)
        for st in streams
    )
    if not has_video:
        return False

    if not text or not str(text).strip():
        return False

    canvas_w, canvas_h, _ = _video_dimensions_and_codec(streams)
    ext = ospath.splitext(file_path)[1] or ".mkv"
    ext_l = ext.lower()
    if ext_l not in (".mkv", ".mp4", ".m4v", ".mov"):
        return False

    media_info = await get_media_info(file_path)
    clip_dur = int(media_info[0]) if media_info and media_info[0] else 0
    if full_duration:
        effective_dur = max(1, clip_dur) if clip_dur > 0 else 86400
    else:
        effective_dur = max(1, min(int(duration), clip_dur)) if clip_dur > 0 else max(1, int(duration))

    base_dir = ospath.dirname(file_path) or "."
    use_ass = ext_l == ".mkv"
    sub_ext = ".ass" if use_ass else ".srt"
    temp_subs = []
    temp_out = f"{ospath.splitext(file_path)[0]}.intro_temp{ext}"

    try:
        text_sub_codecs = {"ass", "ssa", "subrip", "srt", "webvtt", "mov_text", "text"}
        sub_streams = [st for st in streams if st.get("codec_type") == "subtitle"]
        # Map stream index -> extracted+modified temp subtitle file path
        modified_sub_files = {}

        for pos, st in enumerate(sub_streams):
            cname = str(st.get("codec_name") or "").lower()
            if cname not in text_sub_codecs:
                continue
            st_idx = st.get("index")
            fd_s, t_sub = tempfile.mkstemp(prefix=f".intro_sub_{pos}_", suffix=sub_ext, dir=base_dir)
            os.close(fd_s)
            temp_subs.append(t_sub)

            extract_fmt = "ass" if use_ass else "srt"
            ex_cmd = [
                BinConfig.FFMPEG_NAME,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                file_path,
                "-map",
                f"0:{st_idx}",
                "-c:s",
                extract_fmt,
                t_sub,
            ]
            ex_proc = await create_subprocess_exec(*ex_cmd, stdout=PIPE, stderr=PIPE)
            await ex_proc.communicate()
            if ex_proc.returncode == 0 and await aiopath.exists(t_sub) and await get_path_size(t_sub) > 0:
                if use_ass:
                    ok_mod = await sync_to_async(
                        _prepend_cue_to_existing_ass,
                        t_sub,
                        canvas_w,
                        canvas_h,
                        effective_dur,
                        text,
                        text_pos,
                        animation,
                        transition,
                    )
                else:
                    ok_mod = await sync_to_async(
                        _prepend_cue_to_existing_srt,
                        t_sub,
                        effective_dur,
                        text,
                    )
                if ok_mod:
                    modified_sub_files[st_idx] = t_sub

        created_new_sub = None
        if not modified_sub_files:
            fd_s, t_sub = tempfile.mkstemp(prefix=".intro_sub_new_", suffix=sub_ext, dir=base_dir)
            os.close(fd_s)
            temp_subs.append(t_sub)
            if use_ass:
                ok_sub = await sync_to_async(
                    _build_intro_ass_subtitle,
                    t_sub,
                    canvas_w,
                    canvas_h,
                    effective_dur,
                    text,
                    text_pos,
                    animation,
                    transition,
                )
            else:
                ok_sub = await sync_to_async(
                    _build_intro_srt_subtitle,
                    t_sub,
                    effective_dur,
                    text,
                )
            if not ok_sub:
                return False
            created_new_sub = t_sub

        cores, threads = ffmpeg_layout()
        ffmpeg.clear()
        if media_info:
            ffmpeg._total_time = media_info[0]

        cmd = [
            "taskset",
            "-c",
            f"{cores}",
            BinConfig.FFMPEG_NAME,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-progress",
            "pipe:1",
            "-i",
            file_path,
        ]
        # Attach modified/created subtitle files as inputs 1..N
        sub_input_map = {}
        if modified_sub_files:
            for in_idx, (st_idx, sub_fp) in enumerate(modified_sub_files.items(), start=1):
                cmd.extend(["-i", sub_fp])
                sub_input_map[st_idx] = in_idx
        elif created_new_sub:
            cmd.extend(["-i", created_new_sub])

        sub_out_idx = 0
        modified_out_positions = {}
        for st in streams:
            idx = st.get("index")
            ctype = st.get("codec_type")
            if ctype == "subtitle":
                if idx in sub_input_map:
                    cmd.extend(["-map", f"{sub_input_map[idx]}:s:0"])
                    modified_out_positions[sub_out_idx] = st
                else:
                    cmd.extend(["-map", f"0:{idx}"])
                sub_out_idx += 1
            elif ctype in ("video", "audio") or ext_l == ".mkv":
                cmd.extend(["-map", f"0:{idx}"])

        if created_new_sub:
            cmd.extend(["-map", "1:s:0"])

        cmd.extend(["-map_metadata", "0", "-map_chapters", "0", "-c:v", "copy", "-c:a", "copy"])

        sub_codec = "ass" if use_ass else "mov_text"
        if modified_sub_files:
            any_default_sub = any((st.get("disposition") or {}).get("default") for st in sub_streams)
            first_mod_pos = min(modified_out_positions) if modified_out_positions else None
            for s_pos in range(sub_out_idx):
                if s_pos in modified_out_positions:
                    cmd.extend([f"-c:s:{s_pos}", sub_codec])
                    orig_st = modified_out_positions[s_pos]
                    tags = orig_st.get("tags") or {}
                    for t_key in ("language", "title", "handler_name"):
                        t_val = tags.get(t_key)
                        if t_val is not None and str(t_val).strip():
                            cmd.extend([f"-metadata:s:s:{s_pos}", f"{t_key}={t_val}"])
                    disp = orig_st.get("disposition") or {}
                    disp_flags = [
                        flag
                        for flag in ("default", "forced", "hearing_impaired", "visual_impaired", "original", "comment")
                        if disp.get(flag)
                    ]
                    if not any_default_sub and s_pos == first_mod_pos and "default" not in disp_flags:
                        disp_flags.insert(0, "default")
                    cmd.extend([f"-disposition:s:{s_pos}", "+".join(disp_flags) if disp_flags else "0"])
                else:
                    cmd.extend([f"-c:s:{s_pos}", "copy"])
        else:
            for s_pos in range(sub_out_idx):
                cmd.extend([f"-c:s:{s_pos}", "copy"])
            cmd.extend(
                [
                    f"-c:s:{sub_out_idx}",
                    sub_codec,
                    f"-metadata:s:s:{sub_out_idx}",
                    "title=Intro Subtitle",
                    f"-metadata:s:s:{sub_out_idx}",
                    "language=eng",
                    f"-disposition:s:{sub_out_idx}",
                    "default",
                ]
            )

        if ext_l in (".mp4", ".m4v", ".mov"):
            cmd.extend(["-movflags", "+faststart"])

        cmd.extend(["-threads", str(threads), temp_out])

        listener.subproc = await create_subprocess_exec(*cmd, stdout=PIPE, stderr=PIPE)
        await ffmpeg._ffmpeg_progress()
        _, stderr = await listener.subproc.communicate()
        if listener.is_cancelled:
            return False
        if listener.subproc.returncode == 0 and await aiopath.exists(temp_out) and await get_path_size(temp_out) > 0:
            await remove(file_path)
            await move(temp_out, file_path)
            LOGGER.info(
                f"Added Intro Subtitle prefix ({effective_dur}s, no-encode copy, updated_tracks={len(modified_sub_files)}) to {file_path}"
            )
            return True
        err_txt = stderr.decode("utf-8", "replace").strip() if stderr else ""
        LOGGER.warning(f"Intro Subtitle no-encode mux failed on {file_path}: {err_txt}")
        return False
    finally:
        for p in [*temp_subs, temp_out]:
            if p and await aiopath.exists(p):
                with suppress(Exception):
                    await remove(p)


async def apply_intro_subtitle(listener, dl_path: str, gid: str) -> str:
    """Apply configured Intro Subtitle to every applicable video (and sidecar .ass/.srt) in dl_path."""
    if not dl_path or not await aiopath.exists(dl_path):
        return dl_path
    if await aiopath.isfile(dl_path) and (is_archive(dl_path) or is_archive_split(dl_path)):
        return dl_path

    user_dict = getattr(listener, "user_dict", {}) or {}
    enabled = bool(
        user_dict.get("INTRO_SUB_ENABLED")
        if "INTRO_SUB_ENABLED" in user_dict
        else getattr(Config, "INTRO_SUB_ENABLED", False)
    )
    if not enabled:
        return dl_path

    raw_dur = user_dict.get("INTRO_SUB_DURATION", DEFAULT_INTRO_DURATION)
    duration = validate_intro_duration(raw_dur) or DEFAULT_INTRO_DURATION
    full_duration = bool(
        user_dict.get("INTRO_SUB_FULL_DURATION")
        if "INTRO_SUB_FULL_DURATION" in user_dict
        else getattr(Config, "INTRO_SUB_FULL_DURATION", False)
    )

    raw_text = user_dict.get("INTRO_SUB_TEXT") or ""
    font_style = user_dict.get("INTRO_SUB_FONT_STYLE", "normal")
    text = apply_unicode_font_style(str(raw_text), font_style) if raw_text else ""

    raw_img = user_dict.get("INTRO_SUB_IMAGE") or f"intro_sub/{listener.user_id}_intro.png"
    image_path = ""
    temp_downloaded_img = ""
    if raw_img:
        if isinstance(raw_img, str) and raw_img.startswith(("http://", "https://")):
            dl_img = await download_image_thumb(raw_img)
            if dl_img and await aiopath.exists(dl_img):
                image_path = dl_img
                temp_downloaded_img = dl_img
        elif isinstance(raw_img, str) and await aiopath.exists(raw_img):
            image_path = raw_img

    if not text:
        return dl_path

    text_pos = normalize_position_name(
        user_dict.get("INTRO_SUB_TEXT_POSITION"), default="Bottom-Center"
    )
    img_pos = normalize_position_name(
        user_dict.get("INTRO_SUB_IMAGE_POSITION"), default="Top-Right"
    )
    animation = normalize_animation_name(user_dict.get("INTRO_SUB_ANIMATION", "None"))
    transition = normalize_transition_name(user_dict.get("INTRO_SUB_TRANSITION", "None"))

    _video_exts = (".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".wmv", ".m4v", ".ts", ".3gp")
    _sub_exts = (".ass", ".ssa", ".srt", ".vtt")
    is_file = await aiopath.isfile(dl_path)
    video_files = []
    sidecar_subs = []
    if is_file:
        ext_low = ospath.splitext(dl_path)[1].lower()
        if ext_low in _sub_exts:
            sidecar_subs.append(dl_path)
        elif ext_low in _video_exts or (await get_document_type(dl_path))[0]:
            video_files.append(dl_path)
    else:
        for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
            for file_ in sorted(files):
                f_path = ospath.join(dirpath, file_)
                ext_low = ospath.splitext(f_path)[1].lower()
                if ext_low in _sub_exts:
                    sidecar_subs.append(f_path)
                elif ext_low in _video_exts or (await get_document_type(f_path))[0]:
                    video_files.append(f_path)

    sidecar_dur = duration
    if full_duration:
        sidecar_dur = 86400
        if video_files:
            try:
                _vmi = await get_media_info(video_files[0])
                if _vmi and _vmi[0]:
                    sidecar_dur = max(1, int(_vmi[0]))
            except Exception:
                pass
    for sub_fp in sidecar_subs:
        ext_s = ospath.splitext(sub_fp)[1].lower()
        if ext_s in (".ass", ".ssa"):
            await sync_to_async(_prepend_cue_to_existing_ass, sub_fp, 1920, 1080, sidecar_dur, text, text_pos, animation, transition)
        elif ext_s == ".srt":
            await sync_to_async(_prepend_cue_to_existing_srt, sub_fp, sidecar_dur, text)
        elif ext_s == ".vtt":
            await sync_to_async(_prepend_cue_to_existing_vtt, sub_fp, sidecar_dur, text)

    if not video_files:
        if temp_downloaded_img and await aiopath.exists(temp_downloaded_img):
            with suppress(Exception):
                await remove(temp_downloaded_img)
        return dl_path

    ffmpeg = FFMpeg(listener)
    async with task_dict_lock:
        task_dict[listener.mid] = FFmpegStatus(listener, ffmpeg, gid, "Intro Subtitle")

    listener.progress = False
    try:
        async with ff_lock:
            listener.progress = True
            for f_path in video_files:
                if listener.is_cancelled:
                    break
                listener.proceed_count += 1
                listener.subname = ospath.basename(f_path)
                listener.subsize = await get_path_size(f_path)
                await _apply_intro_to_single_video(
                    listener,
                    ffmpeg,
                    f_path,
                    duration=duration,
                    text=text,
                    text_pos=text_pos,
                    image_path=image_path,
                    img_pos=img_pos,
                    animation=animation,
                    transition=transition,
                    full_duration=full_duration,
                )
    finally:
        if temp_downloaded_img and await aiopath.exists(temp_downloaded_img):
            with suppress(Exception):
                await remove(temp_downloaded_img)

    return dl_path
