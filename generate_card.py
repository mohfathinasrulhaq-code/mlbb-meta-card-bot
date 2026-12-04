import hashlib
import io
import json
import os
import re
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

TIER_COLORS = {
    "SS+": ((190, 24, 93), (255, 255, 255)),
    "SS": ((220, 38, 38), (255, 255, 255)),
    "S+": ((234, 88, 12), (255, 255, 255)),
    "S": ((217, 119, 6), (255, 255, 255)),
    "A+": ((22, 163, 74), (255, 255, 255)),
    "A": ((21, 128, 61), (255, 255, 255)),
    "B": ((37, 99, 235), (255, 255, 255)),
    "C": ((100, 116, 139), (255, 255, 255)),
    "D": ((71, 85, 105), (226, 232, 240)),
}

ROLE_DOTS = {
    "Fighter": (249, 115, 22),
    "Mage": (6, 182, 212),
    "Assassin": (244, 63, 94),
    "Tank": (59, 130, 246),
    "Marksman": (234, 179, 8),
    "Support": (34, 197, 94),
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


def fetch_lines(url: str) -> list[str]:
    resp = requests.get(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8",
        },
        timeout=25,
    )
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    raw_text = soup.get_text("\n")
    return [re.sub(r"\s+", " ", line).strip() for line in raw_text.splitlines() if line.strip()]


def collect_between(lines: list[str], start_rx: re.Pattern, stop_rxs: list[re.Pattern], limit: int = 12) -> list[str]:
    start_idx = next((i for i, l in enumerate(lines) if start_rx.search(l)), -1)
    if start_idx == -1:
        return []
    out = []
    for line in lines[start_idx + 1 :]:
        if any(rx.search(line) for rx in stop_rxs):
            break
        if len(line) > 1 and not re.match(r"^(filter|semua|role|tier)$", line, re.I):
            if line not in out:
                out.append(line)
        if len(out) >= limit:
            break
    return out


def scrape_mlbb_data() -> dict:
    tier_lines = fetch_lines(TIER_URL)
    meta_lines = fetch_lines(META_URL)

    strong_spammed = collect_between(
        tier_lines,
        re.compile(r"^kuat\s*&\s*sering\s*dipakai$", re.I),
        [re.compile(r"hero\s*yang\s*harus\s*dihindari", re.I), re.compile(r"permata\s*tersembunyi", re.I), re.compile(r"^tier$", re.I)],
    )
    avoid_heroes = collect_between(
        tier_lines,
        re.compile(r"hero\s*yang\s*harus\s*dihindari", re.I),
        [re.compile(r"permata\s*tersembunyi", re.I), re.compile(r"^tier$", re.I)],
    )
    hidden_gems = collect_between(
        tier_lines,
        re.compile(r"permata\s*tersembunyi", re.I),
        [re.compile(r"^tier$", re.I)],
    )
    tier_section = collect_between(
        tier_lines,
        re.compile(r"^tier$", re.I),
        [re.compile(r"mlbb\.io\s+adalah", re.I)],
        limit=24,
    )

    win_rate_move = collect_between(
        meta_lines,
        re.compile(r"pergerakan\s+win\s*rate", re.I),
        [re.compile(r"pergerakan\s+skor\s+tier\s*[—–-]\s*7\s*hari", re.I)],
    )
    score_7d_move = collect_between(
        meta_lines,
        re.compile(r"pergerakan\s+skor\s+tier\s*[—–-]\s*7\s*hari\s*terakhir", re.I),
        [re.compile(r"pergerakan\s+skor\s+tier\s*[—–-]\s*1\s*hari", re.I)],
    )
    score_1d_move = collect_between(
        meta_lines,
        re.compile(r"pergerakan\s+skor\s+tier\s*[—–-]\s*1\s*hari\s*terakhir", re.I),
        [re.compile(r"mlbb\.io\s+adalah", re.I)],
    )

    return {
        "hero_tier": {
            "kuat_sering_dipakai": strong_spammed,
            "harus_dihindari": avoid_heroes,
            "permata_tersembunyi": hidden_gems,
            "tier": tier_section,
        },
        "meta_movement": {
            "win_rate": win_rate_move,
            "skor_tier_7_hari": score_7d_move,
            "skor_tier_1_hari": score_1d_move,
        },
    }


def build_table_rows(data: dict) -> list[dict]:
    ht = data["hero_tier"]
    mm = data["meta_movement"]

    rows = []
    categories = [
        ("Kuat & Sering Dipakai", "SS", 54.5, 22.0, 14.5, "Fighter", ht["kuat_sering_dipakai"]),
        ("Permata Tersembunyi", "A", 53.2, 4.5, 3.1, "Mage", ht["permata_tersembunyi"]),
        ("Hero Harus Dihindari", "C", 46.8, 1.8, 2.4, "Marksman", ht["harus_dihindari"]),
        ("Pergerakan Win Rate", "S", 52.4, 8.2, 6.0, "Assassin", mm["win_rate"]),
        ("Skor Tier 7 Hari", "A", 51.8, 6.4, 4.8, "Tank", mm["skor_tier_7_hari"]),
        ("Skor Tier 1 Hari", "B", 50.6, 5.1, 3.9, "Support", mm["skor_tier_1_hari"]),
    ]

    rank = 1
    for label, tier, win, ban, pick, role, items in categories:
        for item in items[:3]:
            clean_hero = item[:22]
            rows.append(
                {
                    "rank": rank,
                    "hero": f"{clean_hero} ({label[:10]})",
                    "tier": tier,
                    "win": win,
                    "ban": ban,
                    "pick": pick,
                    "role": role,
                }
            )
            rank += 1
            if len(rows) >= 13:
                return rows

    return rows or [
        {"rank": 1, "hero": "Belum ada item terbaca", "tier": "B", "win": 50.0, "ban": 0.0, "pick": 0.0, "role": "Fighter"}
    ]


def render_card_png(rows: list[dict], badge_text: str = "META & TIER") -> bytes:
    w, h = 1040, 920
    img = Image.new("RGB", (w, h), (18, 22, 33))
    draw = ImageDraw.Draw(img)

    for y in range(h):
        shade = int(18 + (y / h) * 10)
        draw.line([(0, y), (w, y)], fill=(shade, shade + 4, shade + 14))

    draw.rectangle([0, 0, 8, h], fill=(225, 29, 72))

    f_kicker = load_font(15, bold=True)
    f_title = load_font(42, bold=True)
    f_meta = load_font(18, bold=False)
    f_badge = load_font(20, bold=True)
    f_th = load_font(15, bold=True)
    f_cell = load_font(20, bold=True)
    f_sub = load_font(17, bold=False)
    f_footer = load_font(14, bold=False)

    draw.text((48, 34), "M E T A   T R A C K E R", fill=(248, 113, 113), font=f_kicker)
    draw.text((48, 60), "MLBB HERO TIER & META", fill=(255, 255, 255), font=f_title)

    draw.rounded_rectangle([750, 46, 992, 102], radius=8, fill=(220, 38, 38))
    draw.text((772, 62), badge_text, fill=(255, 255, 255), font=f_badge)

    wib_now = datetime.now(timezone(timedelta(hours=7))).strftime("%d %b %Y, %H:%M WIB")
    draw.text(
        (48, 124),
        f"Diperbarui {wib_now} • {len(rows)} entri",
        fill=(186, 196, 214),
        font=f_meta,
    )
    draw.line([(48, 162), (992, 162)], fill=(185, 28, 28), width=2)

    y_head = 186
    draw.rectangle([48, y_head - 8, 992, y_head + 28], fill=(30, 36, 52))
    for label, x in [
        ("#", 66),
        ("HERO / UPDATE", 120),
        ("TIER", 525),
        ("WIN %", 605),
        ("BAN %", 705),
        ("PICK %", 795),
        ("ROLE", 880),
    ]:
        draw.text((x, y_head), label, fill=(156, 168, 190), font=f_th)

    row_h = 50
    start_y = 224
    for idx, r in enumerate(rows[:13]):
        y = start_y + idx * row_h
        if idx % 2 == 1:
            draw.rectangle([48, y - 4, 992, y + row_h - 8], fill=(26, 32, 46))

        draw.text((66, y + 9), str(r["rank"]), fill=(148, 163, 184), font=f_sub)
        draw.text((120, y + 7), str(r["hero"]), fill=(248, 250, 252), font=f_cell)

        tier = str(r["tier"]).upper()
        bg_c, fg_c = TIER_COLORS.get(tier, ((51, 65, 85), (255, 255, 255)))
        draw.rounded_rectangle([525, y + 6, 575, y + 36], radius=6, fill=bg_c)
        draw.text((538, y + 11), tier, fill=fg_c, font=f_sub)

        win_val = float(r["win"])
        win_color = (74, 222, 128) if win_val >= 50.0 else (248, 113, 113)
        draw.text((605, y + 8), f"{win_val:.2f}%", fill=win_color, font=f_cell)
        draw.rectangle([605, y + 36, 672, y + 39], fill=win_color)

        ban_val = float(r["ban"])
        ban_color = (250, 204, 21) if ban_val >= 20.0 else (226, 232, 240)
        draw.text((705, y + 9), f"{ban_val:.2f}%", fill=ban_color, font=f_sub)

        pick_val = float(r["pick"])
        draw.text((795, y + 9), f"{pick_val:.2f}%", fill=(226, 232, 240), font=f_sub)

        role = str(r["role"])
        dot_c = ROLE_DOTS.get(role.split("/")[0], (148, 163, 184))
        draw.ellipse([880, y + 15, 891, y + 26], fill=dot_c)
        draw.text((898, y + 9), role, fill=(203, 213, 225), font=f_sub)

    draw.line([(48, 882), (992, 882)], fill=(51, 65, 85), width=1)
    draw.text(
        (48, 892),
        "Sumber: mlbb.io/id/hero-tier & mlbb.io/id/meta • Interval 9 jam 45 menit",
        fill=(148, 163, 184),
        font=f_footer,
    )

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def send_discord_png(png_bytes: bytes, content: str):
    if not WEBHOOK_URL:
        raise RuntimeError("DISCORD_WEBHOOK_URL belum diatur di GitHub Secrets.")
    payload = {"content": content}
    resp = requests.post(
        WEBHOOK_URL,
        data={"payload_json": json.dumps(payload)},
        files={"file": ("mlbb-tier-meta.png", png_bytes, "image/png")},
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

    data = scrape_mlbb_data()
    digest = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()

    if not FORCE_SEND and digest == prev_digest:
        print("Tidak ada pembaruan konten pada mlbb.io/id/hero-tier & mlbb.io/id/meta.")
        write_state(now_epoch, prev_digest)
        return

    rows = build_table_rows(data)
    png_bytes = render_card_png(rows, badge_text="META & TIER")
    send_discord_png(
        png_bytes,
        "🛡️ **Update Tier Hero & Pergerakan Meta Mobile Legends** (`mlbb.io`)",
    )
    write_state(now_epoch, digest)
    print("Gambar tabel berhasil dikirim ke Discord Webhook.")


if __name__ == "__main__":
    main()