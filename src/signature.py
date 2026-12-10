"""The email signature: picture, role line, phone and links.

Built from the profile (candidate.name, title, home_city, phone, linkedin,
github, portfolio) and config/signature.jpg. Used for the preview in the
setup page, written to workspace/signature.html (paste it into Gmail's
signature box if you send by hand), and sent to the optional Google Sheet
so its drafts carry it.
"""

from __future__ import annotations

import html
import io
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PICTURE = ROOT / "config" / "signature.jpg"


def fields(prof: dict) -> dict:
    c = prof["candidate"]
    return {k: (c.get(k) or "").strip() for k in
            ("name", "title", "home_city", "phone", "email", "linkedin", "github", "portfolio")} | {"city": (c.get("home_city") or "").strip()}


def _url(u: str) -> str:
    return u if u.startswith(("http://", "https://")) else "https://" + u


def links(f: dict) -> list[tuple[str, str]]:
    return [(label, _url(f[k])) for label, k in (("LinkedIn", "linkedin"), ("GitHub", "github"), ("Portfolio", "portfolio")) if f.get(k)]


def as_text(prof: dict) -> str:
    f = fields(prof)
    line2 = " · ".join(x for x in (f["title"], f["city"]) if x)
    line3 = " · ".join([x for x in (f["phone"],) if x] + [u for _, u in links(f)])
    return "\n".join(x for x in ("Best regards,", f["name"], line2, line3) if x)


def as_html(prof: dict, picture_src: str = "") -> str:
    f = fields(prof)
    e = html.escape
    grey = "color:#5f6368;font-size:12px;line-height:1.5;"
    pic = (f'<div style="margin:12px 0 8px"><img src="{e(picture_src)}" width="72" height="72" alt="" '
           f'style="width:72px;height:72px;border-radius:50%;display:block;object-fit:cover"></div>'
           if picture_src else '<div style="height:8px"></div>')
    line2 = " · ".join(e(x) for x in (f["title"], f["city"]) if x)
    parts = ([e(f["phone"])] if f["phone"] else []) + [
        f'<a href="{e(u)}" style="color:#1a73e8;text-decoration:none">{label}</a>' for label, u in links(f)]
    out = f'<div style="margin-top:16px">Best regards,<br>{e(f["name"])}</div>{pic}'
    if line2:
        out += f'<div style="{grey}">{line2}</div>'
    if parts:
        out += f'<div style="{grey}">{" · ".join(parts)}</div>'
    return out


def save_picture(data: bytes) -> Path:
    """Any photo in: cropped to a centred square, 288 px, saved as JPEG."""
    from PIL import Image, ImageOps
    img = Image.open(io.BytesIO(data))
    img = ImageOps.exif_transpose(img).convert("RGB")
    side = min(img.size)
    left, top = (img.width - side) // 2, (img.height - side) // 2
    img = img.crop((left, top, left + side, top + side)).resize((288, 288), Image.LANCZOS)
    PICTURE.parent.mkdir(parents=True, exist_ok=True)
    img.save(PICTURE, "JPEG", quality=88)
    return PICTURE


def write_file(prof: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / "signature.html"
    p.write_text(as_html(prof, "signature.jpg" if PICTURE.is_file() else ""), encoding="utf-8")
    if PICTURE.is_file():
        (out_dir / "signature.jpg").write_bytes(PICTURE.read_bytes())
    return p
