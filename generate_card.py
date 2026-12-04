import hashlib
import io
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin
from bs4 import BeautifulSoup
import requests
from PIL import Image, ImageDraw, ImageFont

TIER_URL = "https://mlbb.io/id/hero-tier"
META_URL = "https://mlbb.io/id/meta"

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
FORCE_SEND = os.environ.get("FORCE_SEND", "false").lower() == "true"

STATE_FILE = "last_meta_hash.txt"
INTERVAL_SECONDS = (9 * 60 + 45) * 60  # 9 jam 45 menit = 35.100 detik

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8",
}

ROLE_WORDS = {
    "tank", "fighter", "assassin", "mage", "marksman", "support",
    "roles", "role", "roles:", "role:",
}

LANE_WORDS = {
    "exp", "exp lane", "jungle", "jungler", "gold", "gold lane",
    "mid", "mid lane", "roam", "roamer", "lanes", "lane", "lanes:", "lane:",
}

NAV_FOOTER_TOKENS = {
    "tools",
    "statistik hero",
    "counter pick",
    "komposisi tim",
    "matchup",
    "daftar item",
    "komunitas",
    "diskusi",
    "panduan",
    "lainnya",
    "kebijakan privasi",
    "kebijakan",
    "privasi",
    "syarat",
    "syarat & ketentuan",
    "tentang kami",
    "kontak",
}

ALL_ROLE_LANE_TOKENS = ROLE_WORDS | LANE_WORDS | NAV_FOOTER_TOKENS | {
    "tier", "semua", "filter", "mlbb.io", "mlbb", ".io", "lane",
}

TIER_STYLES = {
    "SS": ((147, 51, 234), "Pick tier dewa yang menentukan meta"),
    "S": ((220, 38, 38), "Pick tier atas yang mendominasi meta"),
    "A": ((234, 88, 12), "Hero kuat yang konsisten berperforma baik"),
    "B": ((202, 138, 4), "Hero seimbang dengan kekuatan situasional"),
    "C": ((22, 163, 74), "Pick yang layak tapi mungkin butuh koordinasi tim"),
    "D": ((37, 99, 235), "Hero yang saat ini underperforming"),
}


def load_font(size: int, bold: bool = False):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def wrap_text_by_width(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    if not text:
        return []
    words = text.split()
    lines = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def is_role_or_lane_text(text: str) -> bool:
    low = re.sub(r"\s+", " ", text or "").strip().lower()
    if not low:
        return True
    if low in ALL_ROLE_LANE_TOKENS or low.endswith(":"):
        return True

    parts = [p.strip(" ,./-") for p in re.split(r"[,/]+", low) if p.strip(" ,./-")]
    if parts and all(
        p in ALL_ROLE_LANE_TOKENS
        or re.fullmatch(r"(exp|jungle|gold|mid|roam)\s+lane", p)
        or re.fullmatch(r"(tank|fighter|assassin|mage|marksman|support)", p)
        for p in parts
    ):
        return True

    words = [w.strip(" ,./-") for w in low.split() if w.strip(" ,./-")]
    if words and all(w in ALL_ROLE_LANE_TOKENS for w in words):
        return True

    return False


def is_valid_hero_name(name: str) -> bool:
    cleaned = re.sub(r"\s+", " ", name or "").strip()
    low = cleaned.lower()
    if len(cleaned) < 2 or len(cleaned) > 24:
        return False
    if low in NAV_FOOTER_TOKENS or is_role_or_lane_text(cleaned):
        return False
    if re.fullmatch(r"(SS|S|A|B|C|D)", cleaned, re.I):
        return False
    if re.match(
        r"^(pick\s+tier|hero\s+kuat|hero\s+seimbang|pick\s+yang\s+layak|hero\s+yang\s+saat\s+ini|diperbarui|sumber|mlbb\.io)",
        cleaned,
        re.I,
    ):
        return False
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?%?", cleaned):
        return False
    return True


def fetch_soup(url: str) -> BeautifulSoup:
    resp = requests.get(url, headers=HTTP_HEADERS, timeout=25)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return soup


def build_hero_image_lookup(soup: BeautifulSoup, base_url: str) -> dict[str, str]:
    lookup = {}
    for img in soup.find_all("img"):
        src = (img.get("src") or img.get("data-src") or "").strip()
        if not src:
            continue
        full_src = urljoin(base_url, src)
        for attr in ("alt", "title"):
            raw = re.sub(r"\s+", " ", (img.get(attr) or "")).strip()
            cleaned = re.sub(
                r"\b(portrait|icon|avatar|hero|mlbb)\b", "", raw, flags=re.I
            ).strip(" -|:")
            if is_valid_hero_name(cleaned):
                lookup[cleaned.lower()] = full_src

        parent = img.find_parent(["a", "div", "li", "button"])
        if parent:
            p_txt = re.sub(r"\s+", " ", parent.get_text(" ", strip=True)).strip()
            first_token = p_txt.split("•")[0].strip()
            if is_valid_hero_name(first_token) and first_token.lower() not in lookup:
                lookup[first_token.lower()] = full_src
    return lookup


def extract_tier_groups_with_images(
    soup: BeautifulSoup, img_lookup: dict[str, str]
) -> list[dict]:
    groups_map = {}
    for code, (color, default_desc) in TIER_STYLES.items():
        groups_map[code] = {
            "tier": code,
            "color": color,
            "desc": default_desc,
            "heroes": [],
        }

    all_lines = [
        re.sub(r"\s+", " ", s).strip()
        for s in soup.stripped_strings
        if re.sub(r"\s+", " ", s).strip()
    ]

    current_tier = None
    seen_in_tier = {k: set() for k in groups_map}

    for line in all_lines:
        low = line.lower().strip()

        if current_tier is not None and (
            low in NAV_FOOTER_TOKENS or low.startswith("mlbb.io adalah")
        ):
            break

        m_tier = re.fullmatch(r"(SS|S|A|B|C|D)", line)
        if m_tier:
            current_tier = m_tier.group(1)
            continue

        if current_tier is None:
            continue

        if re.match(
            r"^(pick\s+tier|hero\s+kuat|hero\s+seimbang|pick\s+yang\s+layak|hero\s+yang\s+saat\s+ini)",
            line,
            re.I,
        ):
            groups_map[current_tier]["desc"] = line
            continue

        if is_role_or_lane_text(line):
            continue

        if is_valid_hero_name(line):
            key_low = line.lower()
            if key_low not in seen_in_tier[current_tier]:
                seen_in_tier[current_tier].add(key_low)
                groups_map[current_tier]["heroes"].append({
                    "name": line,
                    "img_url": img_lookup.get(key_low),
                })

    ordered_codes = ["SS", "S", "A", "B", "C", "D"]
    return [groups_map[c] for c in ordered_codes if groups_map[c]["heroes"]]


def collect_lines_between(
    lines: list[str], start_rxs: list[re.Pattern], stop_rxs: list[re.Pattern]
) -> list[str]:
    start_idx = next(
        (i for i, l in enumerate(lines) if any(rx.search(l) for rx in start_rxs)), -1
    )
    if start_idx == -1:
        return []
    out = []
    for line in lines[start_idx + 1 :]:
        if any(rx.search(line) for rx in stop_rxs):
            break
        if re.match(r"^diperbarui\s+setiap\s+hari$", line, re.I):
            continue
        if is_role_or_lane_text(line):
            continue
        out.append(line)
    return out


def parse_hero_cards(
    section_lines: list[str], tag_label: str, img_lookup: dict[str, str]
) -> list[dict]:
    items = []
    i = 0
    while i < len(section_lines):
        line = section_lines[i]
        if (
            re.match(r"^(op\s*banget|jebakan|kurang\s*dilirik)$", line, re.I)
            or len(line) > 35
            or not is_valid_hero_name(line)
        ):
            i += 1
            continue

        hero_name = line
        badge = tag_label
        note = ""

        if i + 1 < len(section_lines) and re.match(
            r"^(op\s*banget|jebakan|kurang\s*dilirik)$", section_lines[i + 1], re.I
        ):
            badge = section_lines[i + 1]
            if i + 2 < len(section_lines) and len(section_lines[i + 2]) > 22:
                note = section_lines[i + 2]
                i += 3
            else:
                i += 2
        elif i + 1 < len(section_lines) and len(section_lines[i + 1]) > 22:
            note = section_lines[i + 1]
            i += 2
        else:
            i += 1

        items.append({
            "name": hero_name,
            "badge": badge,
            "note": note,
            "img_url": img_lookup.get(hero_name.lower()),
        })
    return items[:8]


def parse_up_down_movement(
    section_lines: list[str], is_percent: bool, img_lookup: dict[str, str]
) -> dict:
    mode = None
    up_list = []
    down_list = []

    val_pattern = (
        re.compile(r"^([+-]?\d+(?:\.\d+)?)\s*%$")
        if is_percent
        else re.compile(r"^([+-]?\d+(?:\.\d+)?)$")
    )

    pending_hero = None
    for line in section_lines:
        if re.match(r"^naik$", line, re.I):
            mode = "up"
            pending_hero = None
            continue
        if re.match(r"^turun$", line, re.I):
            mode = "down"
            pending_hero = None
            continue
        if re.match(r"^dibandingkan\s+dengan\b", line, re.I) or re.match(
            r"^\d+\s+hari\s+terakhir\s+vs\b", line, re.I
        ):
            continue
        if mode is None:
            continue

        m_val = val_pattern.match(line)
        if m_val and pending_hero:
            num = float(m_val.group(1))
            sign = "+" if num > 0 else ""
            formatted = f"{sign}{num:.2f}%" if is_percent else f"{sign}{num:.2f}"
            entry = {
                "hero": pending_hero,
                "delta": formatted,
                "img_url": img_lookup.get(pending_hero.lower()),
            }
            if mode == "up" and len(up_list) < 10:
                up_list.append(entry)
            elif mode == "down" and len(down_list) < 10:
                down_list.append(entry)
            pending_hero = None
        elif is_valid_hero_name(line):
            pending_hero = line

    return {"up": up_list, "down": down_list}


def scrape_all_categories() -> list[dict]:
    tier_soup = fetch_soup(TIER_URL)
    meta_soup = fetch_soup(META_URL)

    tier_img_lookup = build_hero_image_lookup(tier_soup, TIER_URL)
    meta_img_lookup = build_hero_image_lookup(meta_soup, META_URL)
    combined_imgs = {**meta_img_lookup, **tier_img_lookup}

    tier_lines = [
        re.sub(r"\s+", " ", s).strip()
        for s in tier_soup.stripped_strings
        if re.sub(r"\s+", " ", s).strip()
    ]
    meta_lines = [
        re.sub(r"\s+", " ", s).strip()
        for s in meta_soup.stripped_strings
        if re.sub(r"\s+", " ", s).strip()
    ]

    strong_raw = collect_lines_between(
        tier_lines,
        [re.compile(r"^kuat\s*&\s*sering\s*dipakai$", re.I)],
        [
            re.compile(r"^hero\s*yang\s*harus\s*dihindari$", re.I),
            re.compile(r"^permata\s*tersembunyi$", re.I),
            re.compile(r"^tier$", re.I),
        ],
    )
    avoid_raw = collect_lines_between(
        tier_lines,
        [re.compile(r"^hero\s*yang\s*harus\s*dihindari$", re.I)],
        [
            re.compile(r"^permata\s*tersembunyi$", re.I),
            re.compile(r"^tier$", re.I),
        ],
    )
    gems_raw = collect_lines_between(
        tier_lines,
        [re.compile(r"^permata\s*tersembunyi$", re.I)],
        [re.compile(r"^tier$", re.I)],
    )

    wr_raw = collect_lines_between(
        meta_lines,
        [re.compile(r"^pergerakan\s+win\s*rate$", re.I)],
        [
            re.compile(r"pergerakan\s+skor\s+tier\s*[—–-]\s*7\s*hari\s+terakhir", re.I),
            re.compile(r"pergerakan\s+skor\s+tier\s*[—–-]\s*1\s*hari\s+terakhir", re.I),
        ],
    )
    t7_raw = collect_lines_between(
        meta_lines,
        [re.compile(r"pergerakan\s+skor\s+tier\s*[—–-]\s*7\s*hari\s+terakhir", re.I)],
        [re.compile(r"pergerakan\s+skor\s+tier\s*[—–-]\s*1\s*hari\s+terakhir", re.I)],
    )
    t1_raw = collect_lines_between(
        meta_lines,
        [re.compile(r"pergerakan\s+skor\s+tier\s*[—–-]\s*1\s*hari\s+terakhir", re.I)],
        [re.compile(r"^mlbb\.io\s+adalah", re.I)],
    )

    categories = []

    strong_items = parse_hero_cards(strong_raw, "OP Banget", combined_imgs)
    if strong_items:
        categories.append({
            "id": "kuat-sering-dipakai",
            "title": "Kuat & Sering Dipakai",
            "subtitle": "Sumber: mlbb.io/id/hero-tier",
            "kind": "cards",
            "accent": (234, 179, 8),
            "items": strong_items,
            "caption": "⭐ **Kuat & Sering Dipakai** (`mlbb.io/id/hero-tier`)",
        })

    avoid_items = parse_hero_cards(avoid_raw, "Jebakan", combined_imgs)
    if avoid_items:
        categories.append({
            "id": "hero-harus-dihindari",
            "title": "Hero yang Harus Dihindari",
            "subtitle": "Sumber: mlbb.io/id/hero-tier",
            "kind": "cards",
            "accent": (239, 68, 68),
            "items": avoid_items,
            "caption": "⚠️ **Hero yang Harus Dihindari** (`mlbb.io/id/hero-tier`)",
        })

    gem_items = parse_hero_cards(gems_raw, "Kurang Dilirik", combined_imgs)
    if gem_items:
        categories.append({
            "id": "permata-tersembunyi",
            "title": "Permata Tersembunyi",
            "subtitle": "Sumber: mlbb.io/id/hero-tier",
            "kind": "cards",
            "accent": (20, 184, 166),
            "items": gem_items,
            "caption": "💎 **Permata Tersembunyi** (`mlbb.io/id/hero-tier`)",
        })

    tier_groups = extract_tier_groups_with_images(tier_soup, combined_imgs)
    if tier_groups:
        categories.append({
            "id": "tier-list",
            "title": "TIER",
            "subtitle": "Sumber: mlbb.io/id/hero-tier",
            "kind": "tiers",
            "accent": (225, 29, 72),
            "groups": tier_groups,
            "caption": "🏆 **Daftar TIER Hero** (`mlbb.io/id/hero-tier`)",
        })

    wr_move = parse_up_down_movement(wr_raw, is_percent=True, img_lookup=combined_imgs)
    if wr_move["up"] or wr_move["down"]:
        categories.append({
            "id": "pergerakan-win-rate",
            "title": "Pergerakan win rate",
            "subtitle": "1 hari terakhir vs 7 hari terakhir • Sumber: mlbb.io/id/meta",
            "kind": "movement",
            "accent": (59, 130, 246),
            "movement": wr_move,
            "caption": "📊 **Pergerakan Win Rate** (`mlbb.io/id/meta`)",
        })

    t7_move = parse_up_down_movement(t7_raw, is_percent=False, img_lookup=combined_imgs)
    if t7_move["up"] or t7_move["down"]:
        categories.append({
            "id": "pergerakan-skor-tier-7h",
            "title": "Pergerakan skor tier — 7 hari terakhir",
            "subtitle": "Sumber: mlbb.io/id/meta",
            "kind": "movement",
            "accent": (168, 85, 247),
            "movement": t7_move,
            "caption": "📈 **Pergerakan Skor Tier — 7 Hari Terakhir** (`mlbb.io/id/meta`)",
        })

    t1_move = parse_up_down_movement(t1_raw, is_percent=False, img_lookup=combined_imgs)
    if t1_move["up"] or t1_move["down"]:
        categories.append({
            "id": "pergerakan-skor-tier-1h",
            "title": "Pergerakan skor tier — 1 hari terakhir",
            "subtitle": "Sumber: mlbb.io/id/meta",
            "kind": "movement",
            "accent": (249, 115, 22),
            "movement": t1_move,
            "caption": "⏱️ **Pergerakan Skor Tier — 1 Hari Terakhir** (`mlbb.io/id/meta`)",
        })

    return categories


def download_avatar(url: str | None, size: int) -> Image.Image | None:
    if not url:
        return None
    try:
        r = requests.get(url, headers=HTTP_HEADERS, timeout=10)
        r.raise_for_status()
        im = Image.open(io.BytesIO(r.content)).convert("RGBA")
        im = im.resize((size, size), Image.Resampling.LANCZOS)
        return im
    except Exception:
        return None


def collect_all_image_urls(cat: dict) -> set[str]:
    urls = set()
    kind = cat["kind"]
    if kind == "tiers":
        for grp in cat["groups"]:
            for h in grp["heroes"]:
                if h.get("img_url"):
                    urls.add(h["img_url"])
    elif kind == "cards":
        for it in cat["items"]:
            if it.get("img_url"):
                urls.add(it["img_url"])
    elif kind == "movement":
        for bucket in ("up", "down"):
            for it in cat["movement"][bucket]:
                if it.get("img_url"):
                    urls.add(it["img_url"])
    return urls


def prefetch_avatars(urls: set[str], size: int) -> dict[str, Image.Image]:
    avatars = {}
    if not urls:
        return avatars
    with ThreadPoolExecutor(max_workers=8) as ex:
        futures = {ex.submit(download_avatar, u, size): u for u in urls}
        for fut in as_completed(futures):
            u = futures[fut]
            im = fut.result()
            if im is not None:
                avatars[u] = im
    return avatars


def render_category_png(cat: dict) -> bytes:
    w = 1080
    kind = cat["kind"]

    f_kicker = load_font(13, bold=True)
    f_title = load_font(32, bold=True)
    f_sub = load_font(16, bold=False)
    f_h2 = load_font(20, bold=True)
    f_body = load_font(15, bold=False)
    f_bold = load_font(18, bold=True)
    f_small = load_font(13, bold=True)
    f_foot = load_font(13, bold=False)

    dummy_draw = ImageDraw.Draw(Image.new("RGB", (w, 100), (18, 22, 33)))
    accent = cat["accent"]
    wib_now = datetime.now(timezone(timedelta(hours=7))).strftime("%d %b %Y, %H:%M WIB")

    if kind == "tiers":
        cols_count = 12
        tile_sz = 64
        gap_x = 8
        gap_y = 8
        left_badge_w = 88
        grid_left = 44 + left_badge_w + 14

        avatars_cache = prefetch_avatars(collect_all_image_urls(cat), tile_sz)

        tier_layout = []
        total_h = 156
        for grp in cat["groups"]:
            heroes = [
                h for h in grp["heroes"]
                if not is_role_or_lane_text(h["name"])
                and h["name"].strip().lower() not in NAV_FOOTER_TOKENS
            ][:36]
            if not heroes:
                continue
            rows_needed = max(1, (len(heroes) + cols_count - 1) // cols_count)
            box_h = max(104, 42 + rows_needed * (tile_sz + gap_y) + 12)
            tier_layout.append((grp, heroes, box_h))
            total_h += box_h + 12

        h = total_h + 48
        img = Image.new("RGBA", (w, h), (15, 19, 28, 255))
        draw = ImageDraw.Draw(img)

        draw.text((44, 24), f"{cat['subtitle']} • {wib_now}", fill=(156, 168, 190, 255), font=f_sub)
        draw.text((44, 52), cat["title"], fill=(255, 255, 255, 255), font=f_title)
        draw.line([(44, 102), (w - 44, 102)], fill=(42, 50, 68, 255), width=2)

        y = 120
        for grp, heroes, box_h in tier_layout:
            t_color = grp.get("color", accent)
            draw.rounded_rectangle([44, y, w - 44, y + box_h], radius=8, fill=(24, 29, 42, 255))

            draw.rounded_rectangle(
                [44, y, 44 + left_badge_w, y + box_h], radius=8, fill=(*t_color, 255)
            )
            cx_badge = 44 + left_badge_w // 2
            cy_badge = y + box_h // 2
            t_code = grp["tier"]
            t_font = f_bold if len(t_code) > 1 else f_title
            draw.text((cx_badge - 14, cy_badge - 20), t_code, fill=(255, 255, 255, 255), font=t_font)
            draw.text((cx_badge - 16, cy_badge + 16), "TIER", fill=(241, 245, 249, 255), font=f_kicker)

            draw.text((grid_left, y + 10), grp["desc"], fill=(186, 196, 214, 255), font=f_body)

            gy = y + 36
            for idx, h_obj in enumerate(heroes):
                r_idx = idx // cols_count
                c_idx = idx % cols_count
                tx = grid_left + c_idx * (tile_sz + gap_x)
                ty = gy + r_idx * (tile_sz + gap_y)

                draw.rounded_rectangle([tx, ty, tx + tile_sz, ty + tile_sz], radius=6, fill=(33, 40, 58, 255))
                av = avatars_cache.get(h_obj.get("img_url") or "")
                if av is not None:
                    img.paste(av, (tx, ty), av)
                else:
                    label = h_obj["name"]
                    wrapped = wrap_text_by_width(dummy_draw, label, f_small, tile_sz - 8)[:2]
                    ly = ty + (tile_sz - len(wrapped) * 15) // 2
                    for wline in wrapped:
                        draw.text((tx + 5, ly), wline, fill=(248, 250, 252, 255), font=f_small)
                        ly += 15

            y += box_h + 12

        draw.line([(44, h - 38), (w - 44, h - 38)], fill=(42, 50, 68, 255), width=1)
        draw.text(
            (44, h - 26),
            "1 pesan = 1 kategori • Otomatis update tiap 9 jam 45 menit",
            fill=(148, 163, 184, 255),
            font=f_foot,
        )
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG", optimize=True)
        return buf.getvalue()

    elif kind == "cards":
        card_cols = 4
        margin_x = 44
        gap = 14
        card_w = (w - margin_x * 2 - gap * (card_cols - 1)) // card_cols
        avatar_sz = 44

        avatars_cache = prefetch_avatars(collect_all_image_urls(cat), avatar_sz)

        prepared = []
        for it in cat["items"]:
            note_lines = wrap_text_by_width(dummy_draw, it["note"] or "-", f_body, card_w - 28)[:5]
            c_h = 74 + len(note_lines) * 19 + 14
            prepared.append((it, note_lines, c_h))

        rows_layout = []
        total_h = 124
        for r_start in range(0, len(prepared), card_cols):
            chunk = prepared[r_start : r_start + card_cols]
            row_h = max(c[2] for c in chunk)
            rows_layout.append((chunk, row_h))
            total_h += row_h + gap

        h = total_h + 44
        img = Image.new("RGBA", (w, h), (15, 19, 28, 255))
        draw = ImageDraw.Draw(img)

        draw.text((margin_x, 24), f"{cat['subtitle']} • {wib_now}", fill=(156, 168, 190, 255), font=f_sub)
        draw.text((margin_x, 52), cat["title"], fill=(255, 255, 255, 255), font=f_title)
        draw.line([(margin_x, 102), (w - margin_x, 102)], fill=(42, 50, 68, 255), width=2)

        y = 120
        for chunk, row_h in rows_layout:
            for c_idx, (it, note_lines, _) in enumerate(chunk):
                cx = margin_x + c_idx * (card_w + gap)
                draw.rounded_rectangle([cx, y, cx + card_w, y + row_h], radius=8, fill=(24, 29, 42, 255))

                av = avatars_cache.get(it.get("img_url") or "")
                text_x = cx + 14
                if av is not None:
                    img.paste(av, (cx + 14, y + 14), av)
                    text_x = cx + 68

                draw.text((text_x, y + 14), it["name"][:18], fill=(255, 255, 255, 255), font=f_bold)
                draw.rounded_rectangle([text_x, y + 38, text_x + 112, y + 58], radius=5, fill=(40, 46, 62, 255))
                draw.text((text_x + 10, y + 41), it["badge"][:14], fill=(*accent, 255), font=f_small)

                ny = y + 72
                for nline in note_lines:
                    draw.text((cx + 14, ny), nline, fill=(186, 196, 214, 255), font=f_body)
                    ny += 19

            y += row_h + gap

        draw.line([(margin_x, h - 38), (w - margin_x, h - 38)], fill=(42, 50, 68, 255), width=1)
        draw.text(
            (margin_x, h - 26),
            "1 pesan = 1 kategori • Otomatis update tiap 9 jam 45 menit",
            fill=(148, 163, 184, 255),
            font=f_foot,
        )
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG", optimize=True)
        return buf.getvalue()

    else:
        margin_x = 44
        col_gap = 24
        col_w = (w - margin_x * 2 - col_gap) // 2
        row_h = 46
        row_gap = 8
        avatar_sz = 32

        avatars_cache = prefetch_avatars(collect_all_image_urls(cat), avatar_sz)

        up_items = cat["movement"]["up"]
        down_items = cat["movement"]["down"]
        max_rows = max(len(up_items), len(down_items), 1)
        h = 160 + max_rows * (row_h + row_gap) + 44

        img = Image.new("RGBA", (w, h), (15, 19, 28, 255))
        draw = ImageDraw.Draw(img)

        draw.text((margin_x, 24), f"{cat['subtitle']} • {wib_now}", fill=(156, 168, 190, 255), font=f_sub)
        draw.text((margin_x, 52), cat["title"], fill=(255, 255, 255, 255), font=f_title)
        draw.line([(margin_x, 102), (w - margin_x, 102)], fill=(42, 50, 68, 255), width=2)

        left_x = margin_x
        right_x = margin_x + col_w + col_gap

        draw.text((left_x, 118), "NAIK", fill=(74, 222, 128, 255), font=f_h2)
        draw.text((right_x, 118), "TURUN", fill=(248, 113, 113, 255), font=f_h2)

        y = 152
        for idx in range(max_rows):
            if idx < len(up_items):
                u = up_items[idx]
                draw.rounded_rectangle([left_x, y, left_x + col_w, y + row_h], radius=7, fill=(24, 29, 42, 255))
                av = avatars_cache.get(u.get("img_url") or "")
                tx = left_x + 12
                if av is not None:
                    img.paste(av, (left_x + 10, y + 7), av)
                    tx = left_x + 50
                draw.text((tx, y + 12), u["hero"][:22], fill=(248, 250, 252, 255), font=f_bold)
                draw.text((left_x + col_w - 105, y + 12), u["delta"], fill=(74, 222, 128, 255), font=f_bold)

            if idx < len(down_items):
                d = down_items[idx]
                draw.rounded_rectangle([right_x, y, right_x + col_w, y + row_h], radius=7, fill=(24, 29, 42, 255))
                av = avatars_cache.get(d.get("img_url") or "")
                tx = right_x + 12
                if av is not None:
                    img.paste(av, (right_x + 10, y + 7), av)
                    tx = right_x + 50
                draw.text((tx, y + 12), d["hero"][:22], fill=(248, 250, 252, 255), font=f_bold)
                draw.text((right_x + col_w - 105, y + 12), d["delta"], fill=(248, 113, 113, 255), font=f_bold)

            y += row_h + row_gap

        draw.line([(margin_x, h - 38), (w - margin_x, h - 38)], fill=(42, 50, 68, 255), width=1)
        draw.text(
            (margin_x, h - 26),
            "1 pesan = 1 kategori • Otomatis update tiap 9 jam 45 menit",
            fill=(148, 163, 184, 255),
            font=f_foot,
        )
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG", optimize=True)
        return buf.getvalue()


def send_single_category_message(cat: dict, png_bytes: bytes):
    if not WEBHOOK_URL:
        raise RuntimeError("DISCORD_WEBHOOK_URL belum diatur di GitHub Secrets.")
    payload = {"content": cat["caption"]}
    resp = requests.post(
        WEBHOOK_URL,
        data={"payload_json": json.dumps(payload)},
        files={"file": (f"{cat['id']}.png", png_bytes, "image/png")},
        timeout=30,
    )
    resp.raise_for_status()


def read_state() -> tuple[int, str]:
    if not os.path.exists(STATE_FILE):
        return 0, ""
    raw = open(STATE_FILE, "r", encoding="utf-8").read().strip()
    if "|" not in raw:
        return 0, raw
    ts_str, digest = raw.split("|", 1)
    return int(ts_str or "0"), digest.strip()


def write_state(ts_epoch: int, digest: str):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        f.write(f"{ts_epoch}|{digest}\n")


def main():
    now_epoch = int(datetime.now(timezone.utc).timestamp())
    last_ts, prev_digest = read_state()

    if not FORCE_SEND and last_ts > 0 and (now_epoch - last_ts) < INTERVAL_SECONDS:
        sisa_menit = (INTERVAL_SECONDS - (now_epoch - last_ts)) // 60
        print(f"Belum genap 9 jam 45 menit. Sisa sekitar {sisa_menit} menit.")
        return

    categories = scrape_all_categories()
    digest = hashlib.sha256(
        json.dumps(categories, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    if not FORCE_SEND and digest == prev_digest:
        print("Tidak ada pembaruan kategori pada mlbb.io.")
        write_state(now_epoch, prev_digest)
        return

    for cat in categories:
        png_bytes = render_category_png(cat)
        send_single_category_message(cat, png_bytes)
        time.sleep(1.2)

    write_state(now_epoch, digest)
    print(f"Berhasil mengirim {len(categories)} pesan (1 kategori per pesan).")


if __name__ == "__main__":
    main()