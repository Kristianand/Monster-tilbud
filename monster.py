"""Monster-tilbud: finds discounted Monster energy drinks near you in Norway.

Sources:
  - Tjek / eTilbudsavis: weekly store flyers, location based (no key needed)
  - Kassalapp: current chain prices + price history (API key in .env)

Usage:
  py monster.py            scan and write report/index.html
  py monster.py --email    scan, write report and send it by email
"""
import argparse
import datetime as dt
import html
import json
import os
import re
import smtplib
import statistics
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPORT_DIR = ROOT / "report"
LOG_FILE = ROOT / "logs" / "run.log"

TJEK = "https://squid-api.tjek.com/v2"
KASSAL = "https://kassal.app/api/v1"

# Secrets have no default: they belong in .env or in environment variables, never in git.
DEFAULTS = {
    "KASSAL_API_KEY": "", "ZIP_CODE": "3209", "LAT": "59.131", "LNG": "10.216",
    "RADIUS_KM": "50", "MAX_PRICE_AGE_DAYS": "7",
    "SMTP_HOST": "smtp.gmail.com", "SMTP_PORT": "465",
    "SMTP_USER": "", "SMTP_PASSWORD": "", "EMAIL_TO": "",
}

# Cloud machines run on UTC. Weeks and scan times should be Norwegian.
if hasattr(time, "tzset"):
    os.environ["TZ"] = "Europe/Oslo"
    time.tzset()

# Things that contain "monster" but aren't the drink
EXCLUDE = ["munch", "jam", "monster high", "moonspell", "mask", "sminke", "lego",
           "votter", "mitten", "stx", "truck", "monstera", "nic blue", "topping",
           "vidal", "godteri", "leke", "kostyme"]


# Flavor detection, checked in order (first match wins). Ultra White is shown first in the filter.
VARIANTS = [
    # Signature/edition cans first, since their names also contain "zero" or "gold"
    ("Lando Norris", ["lando"]),
    ("Lewis Hamilton", ["hamilton", "lh44"]),
    ("Rossi", ["rossi", "valentino"]),
    ("Full Throttle", ["full throttle"]),
    ("Rehab", ["rehab"]),
    ("Orange Dreamsicle", ["dreamsicle"]),
    ("Absolutely Zero", ["absolutely"]),
    ("Reserve Pineapple", ["pineapple"]),
    ("Ultra Red White & Blue", ["razz"]),
    ("Ultra White", ["white"]),
    ("Ultra Paradise", ["paradise"]),
    ("Ultra Fiesta", ["fiesta"]),
    ("Ultra Gold", ["gold"]),
    ("Ultra Violet", ["violet"]),
    ("Ultra Black", ["black"]),
    ("Ultra Watermelon", ["watermelon"]),
    ("Ultra Rosa", ["rosa"]),
    ("Strawberry Shot", ["strawberry shot"]),
    ("Strawberry Lemonade", ["strawberry lemonade"]),
    ("Ultra Strawberry", ["strawberry"]),
    ("Ultra Peachy Keen", ["peachy"]),
    ("Ultra Ruby Red", ["ruby", "fantasy red"]),
    ("Ultra Vice Guava", ["guava"]),
    ("Ultra Sunrise", ["sunrise"]),
    ("Ultra Blue Hawaiian", ["hawaiian"]),
    ("Ultra Wild Passion", ["wild passion"]),
    ("Ultra Punk Punch", ["punk punch"]),
    ("Ultra Citra", ["citra"]),
    ("Juiced Bad Apple", ["bad apple"]),
    ("Aussie Lemonade", ["aussie", "lemonade"]),
    ("Viking Berry", ["viking"]),
    ("Juiced Ripper", ["ripper"]),
    ("The Doctor", ["doctor"]),
    ("Java", ["java", "mean bean"]),
    ("Voodoo Grape", ["voodoo"]),
    ("Reserve Orange", ["orange"]),
    ("Electric Blue", ["electric blue"]),
    ("Mixxd", ["mixxd"]),
    ("Mango Loco", ["mango loco", "mango"]),
    ("Pipeline Punch", ["pipeline"]),
    ("Pacific Punch", ["pacific"]),
    ("Rio Punch", ["rio punch"]),
    ("Juiced Monarch", ["monarch"]),
    ("Khaotic", ["khaotic"]),
    ("Mule", ["mule"]),
    ("Nitro", ["nitro"]),
    ("Assault", ["assault"]),
    ("Espresso", ["espresso"]),
    ("Hydro", ["hydro"]),
    ("Zero Sugar", ["zero"]),
]
MIXED = "Mixed / any flavor"
UNCLEAR = "Unclear flavor"
ORIGINAL = "Original (green)"
FIRST_VARIANT = "Ultra White"


NOISE = r"\b(monster|energy|energidrikk|drink|boks|bx|flaske|datovare|usa|stk|brett|green|original)\b"


def variant_of(name):
    n = name.lower()
    if "/" in n or re.search(r"\bog\b|\bburn\b", n):  # e.g. "Monster/Burn", "Monster og Burn"
        return MIXED
    for label, keys in VARIANTS:
        if any(k in n for k in keys):
            return label
    # Unknown flavor: whatever is left of the name after removing brand, volume and packaging words
    rest = re.sub(r"\d+\s*x\s*[\d,.]+\s*(ml|l)|[\d,.]+\s*(ml|l)|x\s*\d+|\(.*?\)|[,.]", " ", n)
    rest = re.sub(NOISE, " ", rest).split()
    if rest == ["ultra"]:
        return UNCLEAR  # "Monster Ultra" alone could be any Ultra flavor
    if rest:
        return " ".join(rest).title()
    # Nothing but brand and size: only the original says "Energy"/"Green"; a bare "Monster" could be any flavor
    return ORIGINAL if re.search(r"energy|green|original", n) else UNCLEAR


def log(msg):
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line)
    LOG_FILE.parent.mkdir(exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_config():
    """Defaults, then .env (this PC), then environment variables (cloud sessions)."""
    cfg = dict(DEFAULTS)
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip()
    for k in cfg:
        if os.environ.get(k):
            cfg[k] = os.environ[k].strip()
    return cfg


def get_json(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": "monster-tilbud/1.0",
                                               "Accept": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def num(s):
    return float(s.replace(",", "."))


def is_monster_drink(text):
    t = text.lower()
    return "monster" in t and not any(x in t for x in EXCLUDE)


def target_week(now):
    """Sunday afternoon/evening looks at next week, otherwise the current week."""
    monday = (now - dt.timedelta(days=now.weekday())).date()
    if now.weekday() == 6 and now.hour >= 12:
        monday += dt.timedelta(days=7)
    return monday, monday + dt.timedelta(days=6)


# ---------- Tjek (flyers) ----------

def tjek_offers(cfg, week_start, week_end):
    lat, lng, radius = cfg["LAT"], cfg["LNG"], int(float(cfg["RADIUS_KM"]) * 1000)
    seen, offers = set(), []
    for q in ["monster", "energidrikk", "energy"]:
        for offset in range(0, 300, 100):
            url = (f"{TJEK}/offers/search?query={urllib.parse.quote(q)}&r_lat={lat}&r_lng={lng}"
                   f"&r_radius={radius}&limit=100&offset={offset}")
            batch = get_json(url)
            for o in batch:
                if o["id"] in seen:
                    continue
                seen.add(o["id"])
                text = f"{o['heading']} {o.get('description') or ''}"
                if o["pricing"].get("currency") != "NOK" or not is_monster_drink(text):
                    continue
                # Flyers also have toys and costumes named "monster": require something drink-like
                if not re.search(r"energ|drikk|pant|boks|brett|\d+(?:[.,]\d+)?\s*(?:ml|l)\b", text.lower()):
                    continue
                start = dt.date.fromisoformat(o["run_from"][:10])
                end = dt.date.fromisoformat(o["run_till"][:10])
                if end < week_start or start > week_end:
                    continue
                offers.append(o)
            if len(batch) < 100:
                break

    stores = {}
    results = []
    dupes = set()
    for o in offers:
        key = (o["dealer_id"], o["heading"].lower(), o["pricing"]["price"])
        if key in dupes:  # same offer printed in several catalogs
            continue
        dupes.add(key)
        dealer_id = o["dealer_id"]
        if dealer_id not in stores:
            try:
                s = get_json(f"{TJEK}/stores?dealer_ids={dealer_id}&r_lat={lat}&r_lng={lng}"
                             f"&r_radius={radius}&order_by=distance&limit=1")
                stores[dealer_id] = f"{s[0]['street']}, {s[0]['city']}" if s else ""
            except Exception:
                stores[dealer_id] = ""
        desc = (o.get("description") or "").replace("\n", " · ")
        pre = o["pricing"].get("pre_price")
        results.append({
            "source": "Flyer (eTilbudsavis)",
            "store": o["dealer"]["name"],
            "location": stores[dealer_id],
            "name": o["heading"].title(),
            "variant": MIXED if re.search(r"varianter|stort utvalg|utvalget kan variere", desc.lower()) else variant_of(o["heading"]),
            "details": desc,
            "price": o["pricing"]["price"],
            "normal_price": pre,
            "per_can": tjek_per_can(o, desc),
            "valid": f"{o['run_from'][:10]} – {o['run_till'][:10]}",
            "image": (o.get("images") or {}).get("thumb"),
            "url": f"https://etilbudsavis.no/{o['dealer']['name'].replace(' ', '-')}?publication={o['catalog_id']}",
            "ref": f"Flyer page {o.get('catalog_page') or '?'}",
            "updated": o.get("publish", "")[:10],
            "used": True,
            "status": "Used",
        })
    return results


def tjek_per_can(o, desc):
    """Best-effort price for one 0.5 l can, parsed from the flyer text."""
    d = desc.lower()
    price = o["pricing"]["price"]
    m = re.search(r"kun\s*([\d,]+)\s*/\s*boks", d)
    if m:
        return num(m.group(1))
    m = re.search(r"(\d+)\s*for\s*([\d,]+)", d)
    if m:
        return round(num(m.group(2)) / int(m.group(1)), 2)
    m = re.search(r"1\s*stk\s*fra\s*([\d,]+)", d)
    if m:
        return num(m.group(1))
    pieces = ((o.get("quantity") or {}).get("pieces") or {}).get("from") or 1
    m = re.search(r"(\d+)\s*x\s*500", d)
    if m:
        pieces = int(m.group(1))
    m = re.search(r"l\s*x\s*(\d+)\b", d) or re.search(r"(\d+)\s*pk\b", o["heading"].lower())  # "0,5 l x 4", "4 PK"
    if m:
        pieces = int(m.group(1))
    if pieces > 1:
        return round(price / pieces, 2)
    m = re.search(r"fra\s*([\d,]+)\s*/\s*l", d)
    if m and abs(num(m.group(1)) - price) < 0.01:
        return round(price / 2, 2)  # price is per liter
    return price


# ---------- Kassalapp (chain prices) ----------

def parse_volume(name):
    """Returns (pieces, liters per piece) from names like '0,5l boks' or '24x500ml'."""
    n = re.sub(r"(\d+)cl", lambda m: f"{int(m.group(1)) * 10}ml", name.lower().replace(" ", ""))
    pieces = 1
    m = re.search(r"(\d+)x(\d+(?:[.,]\d+)?)(ml|l)", n)
    if m:
        pieces = int(m.group(1))
        vol = num(m.group(2)) / (1000 if m.group(3) == "ml" else 1)
        return pieces, vol
    m = re.search(r"(\d+(?:[.,]\d+)?)(ml|l)x(\d+)", n)  # "0,5lx4"
    if m:
        return int(m.group(3)), num(m.group(1)) / (1000 if m.group(2) == "ml" else 1)
    m = re.search(r"(\d+(?:[.,]\d+)?)(ml|l)\b", n)
    if m:
        return 1, num(m.group(1)) / (1000 if m.group(2) == "ml" else 1)
    m = re.search(r"(\d+(?:[.,]\d+)?)(ml|l)", n)
    if m:
        return 1, num(m.group(1)) / (1000 if m.group(2) == "ml" else 1)
    return 1, None


def usual_price(history):
    """The highest price seen at least 3 times. Not the most common price: the history is short, so a
    discount that lasts a few weeks would become the usual price and stop counting as a deal."""
    if len(history) < 3:
        return None
    repeated = [price for price, n in Counter(history).items() if n >= 3]
    return max(repeated) if repeated else statistics.mode(history)


def kassal_products(cfg):
    # In a cloud session the key is a network secret: the proxy adds the header, and we never see it.
    headers = {"Authorization": f"Bearer {cfg['KASSAL_API_KEY']}"} if cfg["KASSAL_API_KEY"] else {}
    max_age = int(cfg.get("MAX_PRICE_AGE_DAYS", 7))
    items, seen = [], set()
    for page in range(1, 6):
        data = get_json(f"{KASSAL}/products?search=monster&size=100&page={page}", headers)["data"]
        for p in data:
            if not p.get("store") or p.get("current_price") is None or p["id"] in seen:
                continue
            seen.add(p["id"])
            cats = [c["name"] for c in (p.get("category") or [])]
            pieces, liters = parse_volume(p["name"])
            if not is_monster_drink(p["name"]) or (liters is None and "Energidrikk" not in cats):
                continue
            liters = liters or 0.5
            price = p["current_price"]
            history = [h["price"] for h in (p.get("price_history") or []) if h.get("price")]
            normal = usual_price(history)
            on_sale = normal is not None and price <= normal * 0.92
            # When the price was last seen: the newest price history entry. Not updated_at, which also
            # changes when only the product info is refreshed and can make an old price look current.
            seen_dates = [h["date"] for h in (p.get("price_history") or []) if h.get("date")]
            last_seen = max(seen_dates)[:10] if seen_dates else ""
            age = (dt.date.today() - dt.date.fromisoformat(last_seen)).days if last_seen else 9999
            fresh = age <= max_age
            items.append({
                "ean": p.get("ean") or "",
                "updated": last_seen,
                "used": fresh,
                "status": "Used" if fresh else f"Excluded: price is {age} days old",
                "ref": f"EAN {p.get('ean') or '–'}",
                "source": "Chain price (Kassalapp)",
                "store": p["store"]["name"],
                "location": "Chain price, may vary by store",
                "name": p["name"],
                "variant": variant_of(p["name"]),
                "details": f"{pieces} × {liters:g} l" if pieces > 1 else f"{liters:g} l",
                "price": price,
                "normal_price": normal if on_sale else None,
                "per_can": round(price / pieces, 2),
                "per_liter": round(price / (pieces * liters), 2),
                "pack": pieces,
                "can_l": liters,
                "on_sale": on_sale,
                "valid": "",
                "image": p.get("image"),
                "url": p.get("url"),
            })
        if len(data) < 100:
            break

    # Same barcode = same product. Use the flavor that stores with a clear name agree on,
    # so e.g. a vague "Monster Ultra 0,5l" gets the right flavor if its EAN is known.
    by_ean = {}
    for i in items:
        if i["ean"] and i["variant"] not in (UNCLEAR, MIXED):
            by_ean.setdefault(i["ean"], []).append(i["variant"])
    for i in items:
        if i["ean"] in by_ean:
            i["variant"] = statistics.mode(by_ean[i["ean"]])
    return items


# ---------- Report ----------

def kr(x):
    return f"{x:,.2f} kr".replace(",", " ").replace(".", ",") if x is not None else ""


def card(d):
    img = f'<img src="{html.escape(d["image"])}" alt="">' if d.get("image") else '<div class="noimg"></div>'
    name = html.escape(d["name"])
    if d.get("url"):
        name = f'<a href="{html.escape(d["url"])}">{name}</a>'
    before = f'<s>{kr(d["normal_price"])}</s>' if d.get("normal_price") else ""
    per_can = f'<div class="muted">≈ {kr(d["per_can"])} per can</div>' if d.get("per_can") else ""
    valid = f'<div class="muted">Valid {html.escape(d["valid"])}</div>' if d.get("valid") else ""
    return f"""<div class="card" data-variant="{html.escape(d["variant"])}">{img}<div class="body">
<div class="store">{html.escape(d["store"])} <span class="tag">{html.escape(d["variant"])}</span></div>
<div class="name">{name}</div>
<div class="muted">{html.escape(d["details"])}</div>
<div class="price">{kr(d["price"])} {before}</div>{per_can}{valid}
<div class="muted small">{html.escape(d["location"])} · {html.escape(d["source"])}</div>
</div></div>"""


def link(d, text):
    return f'<a href="{html.escape(d["url"])}">{html.escape(text)}</a>' if d.get("url") else html.escape(text)


def sources_html(cfg, items):
    """The 'Data sources' tab: per-store summary, rules, and every price that was looked at."""
    summary = {}
    for d in items:
        s = summary.setdefault((d["source"], d["store"]), {"n": 0, "used": 0, "dates": []})
        s["n"] += 1
        s["used"] += d["used"]
        if d.get("updated"):
            s["dates"].append(d["updated"])
    srows = "".join(
        f"<tr><td>{html.escape(src)}</td><td>{html.escape(store)}</td><td class='num'>{s['n']}</td>"
        f"<td class='num'>{s['used']}</td><td class='num'>{s['n'] - s['used']}</td>"
        f"<td>{max(s['dates']) if s['dates'] else ''}</td></tr>"
        for (src, store), s in sorted(summary.items(), key=lambda kv: (kv[0][0], -kv[1]["used"], kv[0][1])))
    rows = "".join(
        f"<tr data-variant='{html.escape(d['variant'])}'{'' if d['used'] else ' class=\"stale\"'}>"
        f"<td>{html.escape(d['store'])}</td><td>{link(d, d['name'])}</td><td>{html.escape(d['variant'])}</td>"
        f"<td class='num'>{kr(d['price'])}</td><td class='num'>{kr(d.get('per_can'))}</td>"
        f"<td>{html.escape(d.get('updated', ''))}</td><td class='small'>{html.escape(d.get('ref', ''))}</td>"
        f"<td>{html.escape(d['status'])}</td></tr>"
        for d in sorted(items, key=lambda d: (not d["used"], d["store"], d["name"].lower())))
    return f"""
<h2>Where the prices come from</h2>
<ul class="rules">
<li><b>Flyers (eTilbudsavis / Tjek):</b> searches the weekly flyers for stores within {cfg["RADIUS_KM"]} km of {cfg["ZIP_CODE"]} for "monster", "energidrikk" and "energy". Every flyer hit counts as a deal. Click a product to open the flyer.</li>
<li><b>Chain prices (Kassalapp):</b> the chains' online shop prices, with price history. It's a deal when the price is at least 8% below its usual price (the highest price seen at least 3 times in the history).
Prices not updated in the last {cfg.get("MAX_PRICE_AGE_DAYS", 7)} days are <b>excluded</b>, since Kassalapp no longer tracks some chains (e.g. Coop, KIWI, REMA).</li>
<li><b>Flavor</b> is read from the product name. Products with the same barcode (EAN) get the same flavor across stores. If the name doesn't say which flavor it is, it's marked "{UNCLEAR}" and only shows under All.</li>
<li>Prices are without pant. The chain's online price can differ from your local store.</li>
</ul>
<h2>Per store</h2>
<div class="tablewrap"><table><tr><th>Source</th><th>Store</th><th class="num">Products</th><th class="num">Used</th><th class="num">Excluded</th><th>Newest price</th></tr>{srows}</table></div>
<h2>All prices checked (<span id="srccount">{len(items)}</span>)</h2>
<div class="tablewrap"><table id="src"><tr><th>Store</th><th>Product</th><th>Flavor</th><th class="num">Price</th><th class="num">Per can</th><th>Updated</th><th>Ref</th><th>Status</th></tr>{rows}</table></div>"""


def filter_chips(deals, ranked):
    counts = {}
    for d in deals + ranked:
        if d["variant"] not in (MIXED, UNCLEAR):
            counts[d["variant"]] = counts.get(d["variant"], 0) + 1
    names = sorted(counts, key=lambda v: (v != FIRST_VARIANT, -counts[v], v))
    if FIRST_VARIANT not in names:
        names.insert(0, FIRST_VARIANT)
    chips = ['<button class="chip on" data-filter="">All</button>'] + [
        f'<button class="chip" data-filter="{html.escape(v)}">{html.escape(v)}</button>' for v in names]
    return f'<div class="chips" id="chips">{"".join(chips)}</div>'


def build_html(cfg, week_start, week_end, deals, ranked, items, errors):
    weeknum = week_start.isocalendar()[1]
    deals_html = "".join(card(d) for d in deals)
    rows = "".join(
        f"<tr data-variant='{html.escape(d['variant'])}'{' class=\"extra\"' if i > 10 else ''}>"
        f"<td class='rank'>{i}</td><td>{html.escape(d['store'])}</td><td>{link(d, d['name'])}</td>"
        f"<td class='num'>{kr(d['price'])}</td><td class='num'>{kr(d['per_can'])}</td>"
        f"<td>{'🔥 Deal' if d.get('deal') else ''}</td><td class='small muted'>{html.escape(d.get('updated', ''))}</td></tr>"
        for i, d in enumerate(ranked, 1))
    err = "".join(f"<p class='err'>⚠ {html.escape(e)}</p>" for e in errors)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Monster Deals</title>
<style>
:root {{ --bg:#f6f7f4; --fg:#16181a; --muted:#666c70; --card:#fff; --line:#e2e4df; --accent:#3c9a1e; --deal:#d9480f; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#111312; --fg:#eceeea; --muted:#9aa09c; --card:#1b1e1c; --line:#2c302d; --accent:#7ed957; --deal:#ff8a4c; }} }}
body {{ margin:0; background:var(--bg); color:var(--fg); font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif; }}
main {{ max-width:960px; margin:0 auto; padding:24px 16px 48px; }}
h1 {{ margin:0 0 4px; font-size:26px; }} h1 span {{ color:var(--accent); }}
h2 {{ margin:32px 0 12px; font-size:19px; }}
.muted {{ color:var(--muted); }} .small {{ font-size:12px; margin-top:6px; }}
.grid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(260px,1fr)); gap:12px; }}
.card {{ display:flex; gap:12px; background:var(--card); border:1px solid var(--line); border-radius:10px; padding:12px; }}
.card img, .noimg {{ width:64px; height:64px; object-fit:contain; flex:none; background:#fff; border-radius:6px; }}
.store {{ font-weight:700; color:var(--accent); }} .name {{ font-weight:600; }}
.name a {{ color:inherit; }}
.price {{ font-size:18px; font-weight:700; color:var(--deal); margin-top:4px; }}
.price s {{ font-size:13px; color:var(--muted); font-weight:400; }}
.empty {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px; }}
.tablewrap {{ overflow-x:auto; }}
table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line); border-radius:10px; }}
th, td {{ text-align:left; padding:8px 10px; border-bottom:1px solid var(--line); }}
th {{ font-size:12px; text-transform:uppercase; color:var(--muted); }}
.num {{ text-align:right; white-space:nowrap; }}
.err {{ color:var(--deal); }}
.chips {{ display:flex; flex-wrap:wrap; gap:6px; margin-top:20px; }}
.chip {{ font:inherit; font-size:13px; padding:5px 12px; border-radius:999px; border:1px solid var(--line);
  background:var(--card); color:var(--fg); cursor:pointer; }}
.chip.on {{ background:var(--accent); border-color:var(--accent); color:#fff; font-weight:600; }}
.tag {{ font-size:11px; font-weight:500; color:var(--muted); border:1px solid var(--line); border-radius:999px; padding:1px 7px; margin-left:4px; }}
.extra, .hide, #sources {{ display:none; }}
#sources.show {{ display:block; }} #dealtab.off {{ display:none; }}
.tabs {{ display:flex; gap:4px; margin-top:16px; border-bottom:1px solid var(--line); }}
.tab {{ font:inherit; font-weight:600; padding:8px 14px; border:0; border-bottom:2px solid transparent; background:none; color:var(--muted); cursor:pointer; }}
.tab.on {{ color:var(--fg); border-bottom-color:var(--accent); }}
tr.stale td {{ color:var(--muted); }} tr.stale td a {{ color:var(--muted); }}
.rules li {{ margin-bottom:6px; }}
td a {{ color:inherit; }}
footer {{ margin-top:32px; font-size:12px; color:var(--muted); }}
</style></head><body><main>
<h1>Monster deals · <span>week {weeknum}</span></h1>
<div class="muted">{week_start:%d.%m} – {week_end:%d.%m.%Y} · within ~{cfg["RADIUS_KM"]} km of {cfg["ZIP_CODE"]} (Vestfold)</div>
{err}
<div class="tabs" id="tabs"><button class="tab on" data-tab="dealtab">Deals</button><button class="tab" data-tab="sources">Data sources</button></div>
{filter_chips(deals, ranked)}
<section id="dealtab">
<h2>🔥 On sale this week (<span id="dealcount">{len(deals)}</span>)</h2>
<div class="grid" id="deals">{deals_html}</div>
<p class="empty{'' if not deals else ' hide'}" id="nodeals">No deals found for this flavor this week. 😢 See the cheapest regular prices below.</p>
<h2>💰 Top 10 cheapest per can</h2>
<div class="tablewrap"><table id="top"><tr><th>#</th><th>Store</th><th>Product</th><th class="num">Price</th><th class="num">Per can</th><th></th><th>Updated</th></tr>{rows}</table></div>
</section>
<section id="sources">{sources_html(cfg, items)}</section>
<script>
(function () {{
  var MIXED = {json.dumps(MIXED)};
  document.getElementById('tabs').addEventListener('click', function (e) {{
    var t = e.target.dataset && e.target.dataset.tab; if (!t) return;
    document.querySelectorAll('.tab').forEach(function (b) {{ b.classList.toggle('on', b.dataset.tab === t); }});
    document.getElementById('dealtab').classList.toggle('off', t !== 'dealtab');
    document.getElementById('sources').classList.toggle('show', t === 'sources');
  }});
  function apply(v) {{
    var m = 0;
    document.querySelectorAll('#src tr[data-variant]').forEach(function (r) {{
      var show = !v || r.dataset.variant === v; r.classList.toggle('hide', !show); if (show) m++;
    }});
    document.getElementById('srccount').textContent = m;
    document.querySelectorAll('.chip').forEach(function (c) {{ c.classList.toggle('on', c.dataset.filter === v); }});
    var n = 0;
    document.querySelectorAll('#deals .card').forEach(function (c) {{
      var show = !v || c.dataset.variant === v || c.dataset.variant === MIXED;
      c.classList.toggle('hide', !show); if (show) n++;
    }});
    document.getElementById('dealcount').textContent = n;
    document.getElementById('nodeals').classList.toggle('hide', n > 0);
    var rank = 0;
    document.querySelectorAll('#top tr[data-variant]').forEach(function (r) {{
      var show = (!v || r.dataset.variant === v) && rank < 10;
      r.classList.remove('extra'); r.classList.toggle('hide', !show);
      if (show) r.querySelector('.rank').textContent = ++rank;
    }});
    try {{ localStorage.setItem('monsterFilter', v); }} catch (e) {{}}
  }}
  document.getElementById('chips').addEventListener('click', function (e) {{
    if (e.target.dataset && 'filter' in e.target.dataset) apply(e.target.dataset.filter);
  }});
  var saved = ''; try {{ saved = localStorage.getItem('monsterFilter') || ''; }} catch (e) {{}}
  if (saved && document.querySelector('.chip[data-filter="' + saved + '"]')) apply(saved);
}})();
</script>
<footer>Updated {dt.datetime.now():%A %d.%m.%Y %H:%M}. Sources: eTilbudsavis/Tjek (flyers) and Kassalapp (chain prices).
Chain prices are the chain's online price and can differ in your local store. Deposit (pant) not included.</footer>
</main></body></html>"""


def export_dashboard(cfg, week_start, week_end, items):
    """Writes the files the online dashboard reads: every price checked, and when/where the scan ran."""
    out = REPORT_DIR / "dashboard"
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for n, d in enumerate(sorted(items, key=lambda d: (d["store"], d["name"].lower())), 1):
        flyer = d["source"].startswith("Flyer")
        rows.append({
            "id": f"p{n:03d}",
            "source": "Flyer" if flyer else "Kassalapp",
            "store": d["store"],
            "product": d["name"],
            "flavor": d["variant"],
            "price": d["price"],
            "per_can": d.get("per_can"),
            "usual_price": d.get("normal_price"),
            "deal": bool(flyer or d.get("on_sale")),
            "used": bool(d["used"]),
            # Comparable with single 0.5 l cans, so it can be ranked in the top 10
            "half_liter": bool(flyer or d.get("can_l") == 0.5),
            "status": d["status"],
            "updated": d.get("updated", ""),
            "ref": d.get("ref", ""),
            "details": d.get("details", ""),
            "where": d.get("location", ""),
            "valid": d.get("valid", ""),
            "url": d.get("url") or "",
        })
    (out / "monster-prices.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    scan = [{
        "week": week_start.isocalendar()[1],
        "week_start": str(week_start),
        "week_end": str(week_end),
        "scanned_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "zip": cfg["ZIP_CODE"],
        "radius_km": float(cfg["RADIUS_KM"]),
        "max_age_days": int(cfg.get("MAX_PRICE_AGE_DAYS", 7)),
    }]
    (out / "monster-scan.json").write_text(json.dumps(scan, ensure_ascii=False), encoding="utf-8")


def send_email(cfg, subject, body):
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = cfg["SMTP_USER"]
    msg["To"] = cfg["EMAIL_TO"]
    msg.attach(MIMEText(body, "html", "utf-8"))
    with smtplib.SMTP_SSL(cfg["SMTP_HOST"], int(cfg["SMTP_PORT"]), timeout=30) as s:
        s.login(cfg["SMTP_USER"], cfg["SMTP_PASSWORD"])
        s.sendmail(cfg["SMTP_USER"], [a.strip() for a in cfg["EMAIL_TO"].split(",")], msg.as_string())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", action="store_true", help="send the report by email")
    args = ap.parse_args()

    cfg = load_config()
    week_start, week_end = target_week(dt.datetime.now())
    log(f"Scanning week {week_start} – {week_end}")

    errors, flyer, chain = [], [], []
    try:
        flyer = tjek_offers(cfg, week_start, week_end)
    except Exception as e:
        errors.append(f"eTilbudsavis failed: {e}")
    try:
        chain = kassal_products(cfg)
    except Exception as e:
        hint = "" if cfg["KASSAL_API_KEY"] else " (no key in .env; in the cloud, add a network secret for kassal.app)"
        errors.append(f"Kassalapp failed: {e}{hint}")
    for e in errors:
        log(e)

    fresh = [c for c in chain if c["used"]]
    log(f"Kassalapp: {len(chain)} Monster prices, {len(fresh)} fresh, {len(chain) - len(fresh)} excluded as outdated")
    deals = flyer + [c for c in fresh if c["on_sale"]]
    deals.sort(key=lambda d: d["per_can"] or 9999)

    ranked = [dict(d, deal=True) for d in flyer if d["per_can"]] + \
             [dict(c, deal=c["on_sale"]) for c in fresh if abs(c["per_liter"] * 0.5 - c["per_can"]) < 0.01]
    ranked.sort(key=lambda d: d["per_can"])
    unique, seen = [], set()
    for d in ranked:
        key = (d["store"], d["name"].lower())
        if key not in seen:
            seen.add(key)
            unique.append(d)
    top10 = unique[:10]

    page = build_html(cfg, week_start, week_end, deals, unique, flyer + chain, errors)
    REPORT_DIR.mkdir(exist_ok=True)
    (REPORT_DIR / "index.html").write_text(page, encoding="utf-8")
    weeknum = week_start.isocalendar()[1]
    (REPORT_DIR / f"{week_start.year}-W{weeknum:02d}.json").write_text(
        json.dumps({"deals": deals, "top10": top10}, ensure_ascii=False, indent=1), encoding="utf-8")
    export_dashboard(cfg, week_start, week_end, flyer + chain)
    log(f"Found {len(deals)} deals ({len(flyer)} flyer, {len(deals) - len(flyer)} chain). Report written.")

    if args.email:
        if not (cfg.get("SMTP_USER") and cfg.get("SMTP_PASSWORD") and cfg.get("EMAIL_TO")):
            log("Email skipped: SMTP_USER / SMTP_PASSWORD / EMAIL_TO not set in .env")
        else:
            best = f" – best {kr(deals[0]['per_can'])}/can at {deals[0]['store']}" if deals else ""
            send_email(cfg, f"🟢 Monster deals week {weeknum}: {len(deals)} found{best}", page)
            log(f"Email sent to {cfg['EMAIL_TO']}")
    return 1 if errors else 0  # a failed source means the data is incomplete


if __name__ == "__main__":
    sys.exit(main())
