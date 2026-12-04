import hashlib
import io
import json
import os
import re
import time
from datetime import datetime, timezone, timedelta
from bs4 import BeautifulSoup
import requests
from PIL import Image, ImageDraw, ImageFont

TIER_URL = "https://mlbb.io/id/hero-tier"
META_URL = "https://mlbb.io/id/meta"

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
FORCE_SEND = os.environ.get("FORCE_SEND", "false").lower() == "true"

STATE_FILE = "last_meta_hash.txt"
INTERVAL_SECONDS = (9 * 60 + 45) * 60  # 9 jam 45 menit = 35.100 detik

NOISE_TOKENS = {
    "tank",
    "fighter",
    "assassin",
    "mage",
    "marksman",
    "support",
    "exp lane",
    "jungle",
    "gold lane",
    "mid lane",
    "roam",
    "roles:",
    "lanes:",
    "role:",
    "lane:",
    "tier",
    "semua",
    "filter",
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
        return ["-"]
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

    return lines or ["-"]


def fetch_lines(url: str) -> list[str]:
    resp = requests.get(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8",
        },
        timeout=25,
    )
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    raw_text = soup.get_text("\n")
    return [
        re.sub(r"\s+", " ", line).strip()
        for line in raw_text.splitlines()
        if line.strip()
    ]


def collect_lines_between(
    lines: list[str],
    start_rxs: list[re.Pattern],
    stop_rxs: list[re.Pattern],
) -> list[str]:
    start_idx = next(
        (i for i, l in enumerate(lines) if any(rx.search(l) for rx in start_rxs)),
        -1,
    )
    if start_idx == -1:
        return []

    out = []
    for line in lines[start_idx + 1 :]:
        if any(rx.search(line) for rx in stop_rxs):
            break
        if re.match(r"^diperbarui\s+setiap\s+hari$", line, re.I):
            continue
        out.append(line)
    return out


def parse_hero_cards(section_lines: list[str], tag_label: str) -> list[dict]:
    items = []
    i = 0
    while i < len(section_lines):
        line = section_lines[i]
        if (
            re.match(r"^(op\s*banget|jebakan|kurang\s*dilirik)$", line, re.I)
            or len(line) > 35
            or line.lower() in NOISE_TOKENS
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

        if hero_name.lower() not in NOISE_TOKENS:
            items.append({"name": hero_name, "badge": badge, "note": note})

    return items[:8]


def is_clean_hero_name(line: str) -> bool:
    low = line.lower().strip()
    if not low or low in NOISE_TOKENS:
        return False
    if low.endswith(":"):
        return False
    if re.match(r"^(ss|s|a|b|c|d)$", line, re.I):
        return False
    if len(line) > 26:
        return False
    # Abaikan kalimat deskripsi tier
    if re.match(
        r"^(pick\s+tier|hero\s+kuat|hero\s+seimbang|pick\s+yang\s+layak|hero\s+yang\s+saat\s+ini)",
        low,
    ):
        return False
    return True


def parse_tier_groups(tier_lines: list[str]) -> list[dict]:
    groups = []
    current = None

    for line in tier_lines:
        m_tier = re.match(r"^(SS|S|A|B|C|D)$", line)
        if m_tier:
            if current and current["heroes"]:
                groups.append(current)
            t_code = m_tier.group(1)
            color, default_desc = TIER_STYLES.get(t_code, ((71, 85, 105), ""))
            current = {
                "tier": t_code,
                "color": color,
                "desc": default_desc,
                "heroes": [],
            }
            continue

        if current is None:
            continue

        low = line.lower().strip()
        if re.match(
            r"^(pick\s+tier|hero\s+kuat|hero\s+seimbang|pick\s+yang\s+layak|hero\s+yang\s+saat\s+ini)",
            low,
        ):
            current["desc"] = line
            continue

        if is_clean_hero_name(line) and line not in current["heroes"]:
            current["heroes"].append(line)

    if current and current["heroes"]:
        groups.append(current)

    return groups


def parse_up_down_movement(section_lines: list[str], is_percent: bool) -> dict:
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
            entry = {"hero": pending_hero, "delta": formatted}
            if mode == "up" and len(up_list) < 10:
                up_list.append(entry)
            elif mode == "down" and len(down_list) < 10:
                down_list.append(entry)
            pending_hero = None
        elif is_clean_hero_name(line):
            pending_hero = line

    return {"up": up_list, "down": down_list}


def scrape_all_categories() -> list[dict]:
    tier_lines = fetch_lines(TIER_URL)
    meta_lines = fetch_lines(META_URL)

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
    tier_raw = collect_lines_between(
        tier_lines,
        [re.compile(r"^tier$", re.I)],
        [re.compile(r"^mlbb\.io\s+adalah", re.I)],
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

    strong_items = parse_hero_cards(strong_raw, "OP Banget")
    if strong_items:
        categories.append({
            "id": "kuat-sering-dipakai",
            "title": "Kuat & Sering Dipakai",
            "subtitle": "Sumber: mlbb.io/id/hero-tier",
            "kind": "cards",
            "accent": (34, 197, 94),
            "items": strong_items,
            "caption": "⭐ **Kuat & Sering Dipakai** (`mlbb.io/id/hero-tier`)",
        })

    avoid_items = parse_hero_cards(avoid_raw, "Jebakan")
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

    gem_items = parse_hero_cards(gems_raw, "Kurang Dilirik")
    if gem_items:
        categories.append({
            "id": "permata-tersembunyi",
            "title": "Permata Tersembunyi",
            "subtitle": "Sumber: mlbb.io/id/hero-tier",
            "kind": "cards",
            "accent": (56, 189, 248),
            "items": gem_items,
            "caption": "💎 **Permata Tersembunyi** (`mlbb.io/id/hero-tier`)",
        })

    tier_groups = parse_tier_groups(tier_raw)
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

    wr_move = parse_up_down_movement(wr_raw, is_percent=True)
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

    t7_move = parse_up_down_movement(t7_raw, is_percent=False)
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

    t1_move = parse_up_down_movement(t1_raw, is_percent=False)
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


def render_category_png(cat: dict) -> bytes:
    w = 1080
    kind = cat["kind"]

    f_kicker = load_font(14, bold=True)
    f_title = load_font(34, bold=True)
    f_sub = load_font(17, bold=False)
    f_h2 = load_font(20, bold=True)
    f_body = load_font(17, bold=False)
    f_bold = load_font(18, bold=True)
    f_foot = load_font(14, bold=False)

    dummy_img = Image.new("RGB", (w, 100), (18, 22, 33))
    dummy_draw = ImageDraw.Draw(dummy_img)

    if kind == "tiers":
        # Hitung tinggi dinamis per blok tier agar tidak terpotong
        tier_blocks = []
        total_h = 165
        hero_box_w = w - 210
        for grp in cat["groups"]:
            heroes_joined = ", ".join(grp["heroes"])
            wrapped_heroes = wrap_text_by_width(dummy_draw, heroes_joined, f_body, hero_box_w)
            block_h = max(84, 48 + len(wrapped_heroes) * 24)
            tier_blocks.append((grp, wrapped_heroes, block_h))
            total_h += block_h + 14
        h = total_h + 56
    elif kind == "cards":
        h = 190 + len(cat["items"]) * 82 + 70
    else:
        max_rows = max(len(cat["movement"]["up"]), len(cat["movement"]["down"]), 1)
        h = 220 + max_rows * 48 + 70

    img = Image.new("RGB", (w, h), (18, 22, 33))
    draw = ImageDraw.Draw(img)

    accent = cat["accent"]
    draw.rectangle([0, 0, 8, h], fill=accent)

    draw.text((44, 28), "MLBB META & TIER • 1 KATEGORI", fill=accent, font=f_kicker)
    draw.text((44, 52), cat["title"], fill=(255, 255, 255), font=f_title)
    wib_now = datetime.now(timezone(timedelta(hours=7))).strftime("%d %b %Y, %H:%M WIB")
    draw.text((44, 98), f"{cat['subtitle']} • {wib_now}", fill=(168, 179, 199), font=f_sub)
    draw.line([(44, 132), (w - 44, 132)], fill=(45, 55, 75), width=2)

    y = 152

    if kind == "tiers":
        for grp, wrapped_heroes, block_h in tier_blocks:
            t_color = grp.get("color", accent)
            draw.rounded_rectangle([44, y, w - 44, y + block_h], radius=8, fill=(26, 32, 46))
            # Badge tier di sisi kiri seperti website sumber
            draw.rounded_rectangle([58, y + 12, 134, y + block_h - 12], radius=8, fill=t_color)
            draw.text((80, y + (block_h // 2) - 18), grp["tier"], fill=(255, 255, 255), font=f_title)
            draw.text((84, y + (block_h // 2) + 20), "TIER", fill=(241, 245, 249), font=f_foot)

            # Deskripsi di atas & daftar hero bersih di bawah
            draw.text((152, y + 12), grp["desc"], fill=(168, 179, 199), font=f_body)
            hy = y + 38
            for hline in wrapped_heroes:
                draw.text((152, hy), hline, fill=(248, 250, 252), font=f_bold)
                hy += 24

            y += block_h + 14

    elif kind == "cards":
        for idx, item in enumerate(cat["items"], start=1):
            draw.rounded_rectangle([44, y, w - 44, y + 68], radius=8, fill=(26, 32, 46))
            draw.text((62, y + 10), f"{idx}. {item['name']}", fill=(248, 250, 252), font=f_bold)
            draw.text((420, y + 11), f"[{item['badge']}]", fill=accent, font=f_body)
            note = item["note"] if item["note"] else "-"
            draw.text((62, y + 38), note[:100], fill=(186, 196, 214), font=f_body)
            y += 82

    else:
        col_mid = w // 2
        draw.text((44, y), "NAIK", fill=(74, 222, 128), font=f_h2)
        draw.text((col_mid + 20, y), "TURUN", fill=(248, 113, 113), font=f_h2)
        y += 34

        up_items = cat["movement"]["up"]
        down_items = cat["movement"]["down"]
        rows_count = max(len(up_items), len(down_items), 1)

        for idx in range(rows_count):
            row_bg = (26, 32, 46) if idx % 2 == 0 else (22, 27, 40)
            draw.rounded_rectangle([44, y, col_mid - 14, y + 38], radius=6, fill=row_bg)
            draw.rounded_rectangle([col_mid + 14, y, w - 44, y + 38], radius=6, fill=row_bg)

            if idx < len(up_items):
                u = up_items[idx]
                draw.text((58, y + 9), f"{idx + 1}. {u['hero']}", fill=(248, 250, 252), font=f_body)
                draw.text((col_mid - 115, y + 9), u["delta"], fill=(74, 222, 128), font=f_bold)

            if idx < len(down_items):
                d = down_items[idx]
                draw.text((col_mid + 28, y + 9), f"{idx + 1}. {d['hero']}", fill=(248, 250, 252), font=f_body)
                draw.text((w - 135, y + 9), d["delta"], fill=(248, 113, 113), font=f_bold)

            y += 48

    draw.line([(44, h - 42), (w - 44, h - 42)], fill=(45, 55, 75), width=1)
    draw.text(
        (44, h - 30),
        "1 pesan = 1 kategori • Interval pembaruan 9 jam 45 menit",
        fill=(148, 163, 184),
        font=f_foot,
    )

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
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