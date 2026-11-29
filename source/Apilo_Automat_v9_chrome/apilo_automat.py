import csv, io, unicodedata, re, sqlite3, sys, subprocess, json, time, os, shutil, urllib.request, urllib.parse, threading, queue, webbrowser, hashlib
from html.parser import HTMLParser
import html
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox
import ttkbootstrap as tb
import customtkinter as ctk
from tkinter import ttk  # Native ttk tables and tabs; CustomTkinter provides rounded action buttons.

APP_DIR = Path.home() / "ApiloAutomat"
APP_DIR.mkdir(exist_ok=True)
DB_PATH = APP_DIR / "produkty.db"


def bundled_resource_path(name):
    """Locate a bundled resource in source runs and PyInstaller macOS app bundles."""
    candidates = [Path(__file__).resolve().parent / name]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / name)
    if sys.platform == "darwin" and getattr(sys, "frozen", False):
        # PyInstaller .app resources are stored in Contents/Resources.
        candidates.append(Path(sys.executable).resolve().parent.parent / "Resources" / name)
    return next((candidate for candidate in candidates if candidate.exists()), candidates[0])


def open_local_path(path):
    """Open a local folder/file with the platform's default file manager."""
    path = str(path)
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", path])
        elif os.name == "nt":
            os.startfile(path)
        else:
            subprocess.Popen(["xdg-open", path])
        return True
    except Exception:
        return False


def chrome_profile_paths():
    """Return the default Chrome user-data directory for the current OS."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Google" / "Chrome"
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data"
    return Path.home() / ".config" / "google-chrome"


def chrome_executable_candidates():
    """Known Chrome executable locations for supported desktop platforms."""
    if sys.platform == "darwin":
        return [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ]
    if os.name == "nt":
        return [
            Path(r"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"),
            Path(r"C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe"),
            Path.home() / r"AppData\\Local\\Google\\Chrome\\Application\\chrome.exe",
        ]
    return [
        Path("/usr/bin/google-chrome"),
        Path("/usr/bin/google-chrome-stable"),
        Path("/usr/bin/chromium"),
        Path("/usr/bin/chromium-browser"),
    ]


def open_chrome_url(url):
    """Open a URL in Google Chrome when available, otherwise use the system browser."""
    chrome = next((item for item in chrome_executable_candidates() if item.exists()), None)
    if chrome:
        subprocess.Popen([str(chrome), str(url)])
        return True
    return webbrowser.open(str(url))


def db():
    c = sqlite3.connect(DB_PATH)
    c.execute("""CREATE TABLE IF NOT EXISTS products(
        product_key TEXT, sku TEXT, ean TEXT, name TEXT,
        unit_weight REAL, updated_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    # Migrate older Apilo Automat databases in-place.
    cols = {row[1] for row in c.execute("PRAGMA table_info(products)").fetchall()}
    migrations = {
        "product_key": "TEXT",
        "sku": "TEXT",
        "ean": "TEXT",
        "name": "TEXT",
        "unit_weight": "REAL",
        "length_cm": "REAL",
        "width_cm": "REAL",
        "height_cm": "REAL",
        "updated_at": "TEXT"
    }
    for col, typ in migrations.items():
        if col not in cols:
            c.execute(f"ALTER TABLE products ADD COLUMN {col} {typ}")
    cols = {row[1] for row in c.execute("PRAGMA table_info(products)").fetchall()}
    # Carry values forward from the v1 schema (weight_kg / sku / ean).
    if "weight_kg" in cols:
        c.execute("UPDATE products SET unit_weight=weight_kg WHERE unit_weight IS NULL AND weight_kg IS NOT NULL")
    c.execute("""UPDATE products SET product_key =
        CASE WHEN sku IS NOT NULL AND TRIM(sku)<>'' THEN sku
             WHEN ean IS NOT NULL AND TRIM(ean)<>'' THEN 'EAN:' || ean
             ELSE 'NAME:' || COALESCE(name,'') END
        WHERE product_key IS NULL OR TRIM(product_key)=''""")
    # Avoid unique-index creation failing if a legacy DB has duplicate keys.
    c.execute("CREATE INDEX IF NOT EXISTS idx_products_product_key ON products(product_key)")
    c.execute("""CREATE TABLE IF NOT EXISTS learning_examples(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        carrier_family TEXT NOT NULL,
        composition_signature TEXT NOT NULL,
        chosen_dimension TEXT NOT NULL,
        order_id TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_learning_signature ON learning_examples(carrier_family, composition_signature)")
    # Persistent local processing history. Successful orders are archived here;
    # failed orders remain in the active queue with their last error.
    c.execute("""CREATE TABLE IF NOT EXISTS order_processing(
        record_id TEXT PRIMARY KEY,
        order_id TEXT NOT NULL,
        signature TEXT NOT NULL,
        state TEXT NOT NULL,
        message TEXT DEFAULT '',
        snapshot_json TEXT NOT NULL,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_order_processing_state ON order_processing(state, updated_at)")
    # Product research queue is internal only; confirmed results are saved automatically.
    # No approval dialog is shown during normal imports.
    c.execute("""CREATE TABLE IF NOT EXISTS product_research(
        product_key TEXT PRIMARY KEY, sku TEXT, ean TEXT, name TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending', results_json TEXT DEFAULT '[]',
        last_searched TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    product_cols = {row[1] for row in c.execute("PRAGMA table_info(products)").fetchall()}
    for col, typ in {"source_url":"TEXT", "source_title":"TEXT", "verified":"INTEGER DEFAULT 0", "weight_note":"TEXT"}.items():
        if col not in product_cols:
            c.execute(f"ALTER TABLE products ADD COLUMN {col} {typ}")
    c.commit()
    return c

def s(v):
    return "" if v is None else str(v).strip()

def order_signature(order):
    """Stable identity for one imported order revision (order number + contents)."""
    items=[]
    for it in order.get("items", []):
        items.append({
            "key": str(it.get("key") or it.get("sku") or it.get("ean") or it.get("name") or ""),
            "name": str(it.get("name") or ""),
            "qty": round(float(it.get("qty", 0) or 0), 4)
        })
    items.sort(key=lambda x: (x["key"], x["name"], x["qty"]))
    payload={"delivery": str(order.get("delivery", "")), "items": items}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()

def processing_record_id(order_id, signature):
    return hashlib.sha256((str(order_id) + "\0" + str(signature)).encode("utf-8")).hexdigest()

def save_order_processing(order_id, order, state, message=""):
    signature=order_signature(order)
    record_id=processing_record_id(order_id, signature)
    snapshot=json.dumps(order, ensure_ascii=False)
    c=db()
    c.execute("""INSERT INTO order_processing(record_id,order_id,signature,state,message,snapshot_json,updated_at)
                 VALUES(?,?,?,?,?,?,CURRENT_TIMESTAMP)
                 ON CONFLICT(record_id) DO UPDATE SET
                 state=CASE WHEN order_processing.state='success' AND excluded.state='error'
                            THEN order_processing.state ELSE excluded.state END,
                 message=CASE WHEN order_processing.state='success' AND excluded.state='error'
                              THEN order_processing.message ELSE excluded.message END,
                 snapshot_json=CASE WHEN order_processing.state='success' AND excluded.state='error'
                                    THEN order_processing.snapshot_json ELSE excluded.snapshot_json END,
                 updated_at=CURRENT_TIMESTAMP""",
              (record_id, str(order_id), signature, state, str(message or ""), snapshot))
    c.commit(); c.close()
    return record_id

def get_order_processing(order_id, order):
    signature=order_signature(order)
    record_id=processing_record_id(order_id, signature)
    c=db()
    row=c.execute("SELECT state,message,updated_at FROM order_processing WHERE record_id=?",(record_id,)).fetchone()
    c.close()
    return (record_id, row) if row else (record_id, None)

def load_completed_orders():
    c=db()
    rows=c.execute("SELECT record_id,order_id,snapshot_json,message,updated_at FROM order_processing WHERE state='success' ORDER BY updated_at DESC").fetchall()
    c.close()
    out={}
    for record_id, order_id, snapshot, message, updated_at in rows:
        try: order=json.loads(snapshot)
        except Exception: continue
        out[record_id]={"id":order_id,"order":order,"message":message,"updated_at":updated_at}
    return out

def num(v, default=0.0):
    try: return float(s(v).replace(",", "."))
    except: return default

def package_multiplier_from_name(name):
    """Read units contained in one sold product/set title.

    Supports common Apilo wording: 'zestaw 2 szt.', '12 sztuk',
    'CX XBrake 600ml x6', '400g kartusz x12 karton'.
    A leading order quantity is handled separately by the CSV quantity field.
    """
    t = (name or "").lower().replace(",", ".")
    patterns = [
        # Apilo product titles sometimes include the ordered multiplier at the start,
        # e.g. "6x Woda demineralizowana ... 5L".
        r"^\s*(\d+)\s*[x×]\s*(?=.*?(?:\b[45]\s*l\b|\b[45]000\s*ml\b))",
        r"zestaw\s*(\d+)\s*(?:[x×]\s*)?(?:szt|sztuk|sztuki)\b",
        r"(?:^|\s)(\d+)\s*[x×]\s*szt(?:uk|uki)?\b",
        r"(?:^|\s)(\d+)\s*(?:szt|sztuk|sztuki)\b",
        r"(?:kartusz|tuba|butel\w*)[^,;]{0,35}?[x×]\s*(\d+)\b",
        r"[0-9]+(?:\.[0-9]+)?\s*(?:kg|g|ml|l)\b[^,;]{0,35}?[x×]\s*(\d+)\s*(?:karton|szt|sztuk)?\b",
        r"(?:^|\s)(\d+)\s*[x×]\s*(?:[0-9]+(?:\.[0-9]+)?\s*(?:kg|g|ml|l)\b)",
        r"(?:[0-9]+(?:\.[0-9]+)?\s*(?:kg|g|ml|l)\b)\s*[x×]\s*(\d+)\b",
    ]
    for pattern in patterns:
        m = re.search(pattern, t)
        if m:
            return max(1, int(m.group(1)))
    return 1


def physical_unit_count(name, quantity=1):
    """Number of physical pieces represented by a CSV line."""
    try:
        ordered = max(1, int(float(quantity or 1)))
    except (TypeError, ValueError):
        ordered = 1
    return package_multiplier_from_name(name) * ordered


def is_small_accessory_name(name):
    """Recognize known tiny accessories; never infer this from unknown names."""
    t = unicodedata.normalize("NFKD", (name or "").lower())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    known_small = any(word in t for word in (
        "zawieszk", "wunder baum", "zapach", "odswiezacz", "odświeżacz",
        "air freshener", "car perfume", "perfum samochod", "perfum do auta",
        "recznik", "mikrofibr", "szczotk", "snieg", "śnieg",
        "rekawiczk", "glove", "szpachel", "klej", "glue", "adhesive", "epoksyd"
    ))
    silicone_seal_care = "silikon" in t and "uszczelek" in t
    return known_small or silicone_seal_care


def is_small_glue_name(name):
    """Recognize small glue/epoxy products that fit InPost A up to five units."""
    t = unicodedata.normalize("NFKD", (name or "").lower())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    return any(token in t for token in (
        "klej", "glue", "adhesive", "epoksyd", "epoxy", "epoks"
    ))


def mixed_order_requires_c(items, liquid_4_5l=0, carton_count=0):
    """Return True for mixed orders that should be safely upsized to parcel C.

    Rules requested for warehouse packing:
    - Any 4-5 L canister together with another product line/unit => C.
    - CX80 XBrake 600 ml x12 (or larger) together with a grease carton => C.
    The rule is intentionally conservative and does not apply to a lone small item.
    """
    if not items:
        return False
    # Count distinct physical units represented by the order lines.
    physical_total = sum(physical_unit_count(it.get("name", ""), it.get("qty", 1)) for it in items)
    if liquid_4_5l >= 1 and physical_total > liquid_4_5l:
        return True
    has_xbrake_multipack = False
    has_grease_carton = False
    for it in items:
        title = unicodedata.normalize("NFKD", str(it.get("name", "")).lower())
        title = "".join(ch for ch in title if not unicodedata.combining(ch))
        qty = max(1, int(float(it.get("qty", 1) or 1)))
        multiplier = package_multiplier_from_name(title) * qty
        if ("xbrake" in title or "x brake" in title) and multiplier >= 12:
            has_xbrake_multipack = True
        grease_pack_marker = bool(re.search(r"(?:karton|(?:12|24)\s*[x×]\s*szt|[x×]\s*(?:12|24)\s*szt)", title))
        if ("smar" in title or "grease" in title) and (multiplier >= 12 or grease_pack_marker):
            has_grease_carton = True
    return has_xbrake_multipack and has_grease_carton


def is_small_glue_order(items):
    """True only when the order consists exclusively of 1–5 glue items."""
    if not items:
        return False
    count = 0
    for item in items:
        title = str(item.get("name", ""))
        if not is_small_glue_name(title):
            return False
        count += physical_unit_count(title, item.get("qty", 1))
    return 1 <= count <= 5


def is_tiny_scent_name(name):
    t = (name or "").lower().replace(",", ".")
    return bool(re.search(r"(?<![0-9])50\s*ml\b", t)) or any(
        token in t for token in (
            "zawieszka", "zawieszki", "wunder baum", "zapach",
            "odswiezacz", "odświeżacz", "air freshener", "car perfume",
            "perfum samochod", "perfum do auta"
        )
    )


def liquid_container_count_4_5l(name, quantity=1):
    """Count 4-5 L containers; pack rule is max four containers per parcel."""
    t = (name or "").lower().replace(",", ".")
    if not re.search(r"(?<![0-9])(?:4|5)\s*l\b|(?<![0-9])(?:4000|5000)\s*ml\b", t):
        return 0
    # A title multiplier describes the number of containers in one sold set.
    return physical_unit_count(name, quantity)

def carton_count_from_name(name, quantity=1):
    """Count shipping cartons separately from units inside a carton.

    '1x KARTON X12' means one carton containing 12 units, not 12 cartons.
    '2x KARTON X12' means two shipping cartons.
    """
    t = (name or "").lower().replace(",", ".")
    qty = max(1, int(float(quantity or 1)))
    # Grease multipacks such as '400g 12x sztuk' are one carton per ordered line.
    grease_pack = any(word in t for word in ("smar", "grease")) and package_multiplier_from_name(t) > 1 and bool(re.search(r"[x×]\s*szt", t))
    if grease_pack:
        return qty
    if "karton" not in t and "kartony" not in t and "kartonow" not in t:
        return 0
    # Leading '2x karton' is the number of cartons. 'karton x12' is pack size.
    leading = re.search(r"^\s*(\d+)\s*[x×]\s*karton\b", t)
    if leading:
        cartons = int(leading.group(1))
    else:
        plural = re.search(r"\b(\d+)\s+karton(?:y|ów|ow)\b", t)
        # 'karton x12' / 'karton 12x' describes units per carton, not carton count.
        cartons = int(plural.group(1)) if plural else 1
    return max(1, cartons) * qty


def diesel_skydd_carton_total_weight(name, quantity=1):
    """Special shop rule: Black Arrow Diesel Skydd 1L, carton x12.
    One carton weighs 12 kg; two or more cartons are entered as 20 kg total.
    """
    t = (name or "").lower()
    if not ("skydd" in t and "diesel" in t and "karton" in t):
        return None
    has_12_pack = bool(re.search(r"karton\s*[x×]\s*12\b", t) or re.search(r"\b12\s*[x×]\s*szt", t) or re.search(r"\b12\s+sztuk\b", t))
    if not has_12_pack:
        return None
    qty = max(1, int(float(quantity or 1)))
    leading = re.search(r"^\s*(\d+)\s*[x×]\s*karton\b", t)
    cartons_in_title = int(leading.group(1)) if leading else 1
    cartons = cartons_in_title * qty
    return 12.0 if cartons == 1 else 20.0


def diesel_skydd_individual_total_weight(name, quantity=1):
    """Individually sold Black Arrow Diesel Skydd 1L bottles: 1 kg each.
    The x12 carton rule is handled separately and always takes precedence.
    """
    t = (name or "").lower().replace(",", ".")
    if not ("skydd" in t and "diesel" in t):
        return None
    # Do not apply the individual-bottle rule to carton/multipack titles.
    if "karton" in t or re.search(r"\b12\s*[x×]\s*szt", t) or re.search(r"\b12\s+sztuk\b", t):
        return None
    if not re.search(r"(?<![0-9])1\s*l\b|(?<![0-9])1000\s*ml\b", t):
        return None
    qty = max(1, int(float(quantity or 1)))
    return float(qty)  # 1 L = 1 kg per separately sold bottle

def is_grease_cartridge(name):
    """True only for a clearly identified 400 g grease cartridge/tube.

    Do not apply the cartridge rule to tubs, cans, buckets or other weights.
    """
    t = (name or "").lower().replace(",", ".")
    grease = any(word in t for word in ("smar", "grease"))
    cartridge = any(word in t for word in ("kartusz", "kartusze", "kartusza", "kartuszy", "tuba", "tubie"))
    weight_400g = bool(re.search(r"(?<![0-9])400\s*g\b|(?<![0-9])0\.4\s*kg\b", t))
    return grease and cartridge and weight_400g and carton_count_from_name(t, 1) == 0 and package_multiplier_from_name(t) == 1


def grease_400g_pack_count(name, price=None):
    """Return physical 400 g grease cartridges per sold offer, using price bands.

    The user's confirmed shop rule for Mobilgrease XHP 222 400 g:
    26.90-29.90 PLN = single cartridge; 329.90-599.99 PLN = carton of 12;
    600 PLN or more = two cartons (24). Ambiguous prices are not guessed.
    """
    t = str(name or "").lower().replace(",", ".")
    if not (any(word in t for word in ("smar", "grease"))
            and re.search(r"(?<![0-9])400\s*g\b|(?<![0-9])0\.4\s*kg\b", t)):
        return None
    try:
        p = float(str(price or "").replace("PLN", "").replace("zł", "").replace(" ", "").replace(",", "."))
    except (TypeError, ValueError):
        return None
    if 26.90 <= p <= 29.90:
        return 1
    if 329.90 <= p < 600.00:
        return 12
    if p >= 600.00:
        return 24
    return None


def grease_cartridge_count(items):
    """Physical count of 400 g grease cartridges; price distinguishes pack sizes."""
    total = 0
    for item in items or []:
        per_offer = grease_400g_pack_count(item.get("name", ""), item.get("price"))
        if per_offer is None:
            continue
        total += per_offer * max(1, int(float(item.get("qty", 1) or 1)))
    return total


def volume_from_name(name):
    """Infer a practical kg value from an explicit mass/capacity in the title.

    For liquids, use the shop's simple 1 L ~= 1 kg rule. Explicit g/kg values
    are treated as mass. A recognized pack multiplier is applied to one sold
    offer (CSV order quantity is multiplied later by recalc()).
    """
    t = (name or "").lower().replace(",", ".")
    hits = re.findall(r"(?<![\d])([0-9]+(?:\.[0-9]+)?)\s*(kg|g|ml|l)\b", t)
    if not hits:
        return None
    vals = []
    for number, unit in hits:
        value = float(number)
        if unit in ("g", "ml"):
            value /= 1000.0
        vals.append(value)
    # Product titles can contain several specifications (e.g. model numbers
    # plus a capacity); use the largest explicit mass/capacity, not dimensions.
    amount = max(vals)
    multiplier = package_multiplier_from_name(t)
    result = amount * multiplier
    return round(result, 3) if result > 0 else None


def title_has_explicit_weight(name):
    """True when a title contains a usable kg/g/L/ml amount."""
    return volume_from_name(name) is not None

def count_20l_units(name, quantity=1):
    """Count separate 20-litre containers; every container needs its own label."""
    t = (name or "").lower().replace(",", ".")
    has_20l = bool(re.search(r"(?<![\d])20\s*l\b", t))
    if not has_20l:
        return 0
    return package_multiplier_from_name(t) * max(1, int(float(quantity or 1)))

def normalize_header(value):
    text = s(value).replace("\ufeff", "").strip().lower()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"[\s_\-]+", " ", text)
    return text.strip()

def detect_csv_delimiter(sample):
    candidates = [";", ",", "\t", "|"]
    try:
        return csv.Sniffer().sniff(sample, delimiters=";,\t|").delimiter
    except csv.Error:
        lines = [line for line in sample.splitlines()[:30] if line.strip()]
        scores = {}
        for delimiter in candidates:
            counts = [len(next(csv.reader([line], delimiter=delimiter))) for line in lines]
            useful = [count for count in counts if count > 1]
            scores[delimiter] = (len(useful), max(useful, default=0), len(set(useful)) == 1)
        return max(candidates, key=lambda d: scores[d])

def load_csv(path):
    # Read using a real CSV stream (newline='') so quoted fields containing
    # line breaks do not split records. Try common Apilo/Windows encodings.
    last_error = None
    raw = None
    for encoding in ("utf-8-sig", "cp1250", "latin-1"):
        try:
            with open(path, "r", encoding=encoding, newline="") as handle:
                raw = handle.read()
            break
        except UnicodeDecodeError as exc:
            last_error = exc
    if raw is None:
        raise ValueError("Nie można odczytać pliku CSV: " + str(last_error))

    sample = raw[:50000]
    delim = detect_csv_delimiter(sample)
    rows = list(csv.reader(io.StringIO(raw, newline=""), delimiter=delim, quotechar='"', strict=False))
    rows = [row for row in rows if any(s(cell) for cell in row)]
    if not rows:
        raise ValueError("Plik CSV jest pusty.")

    required = {
        "Nr zamówienia": {"nr zamowienia", "numer zamowienia", "id zamowienia", "order id", "order number"},
        "Nazwa produktu": {"nazwa produktu", "produkt", "product name", "item name"},
        "Ilość produktu": {"ilosc produktu", "ilosc", "quantity", "qty"},
        "SKU produktu": {"sku produktu", "sku", "product sku"},
        "EAN produktu": {"ean produktu", "ean", "barcode"},
        "Cena produktu": {"cena produktu", "cena", "price", "unit price", "cena brutto", "wartosc produktu", "wartosc brutto"},
        "Nazwa wysyłki": {"nazwa wysylki", "metoda dostawy", "sposob dostawy", "delivery method", "shipping method"}
    }
    header_row_index = None
    header_map = None
    best_score = -1
    for index, row in enumerate(rows[:100]):
        normalized = [normalize_header(cell) for cell in row]
        mapped = {}
        for canonical, aliases in required.items():
            for col_index, header in enumerate(normalized):
                if header in aliases:
                    mapped[canonical] = col_index
                    break
        score = (3 if "Nr zamówienia" in mapped else 0) + (3 if "Nazwa produktu" in mapped else 0) + len(mapped)
        if score > best_score:
            best_score, header_row_index, header_map = score, index, mapped
        if "Nr zamówienia" in mapped and "Nazwa produktu" in mapped:
            break
    if not header_map or "Nr zamówienia" not in header_map:
        raise ValueError("Nie znaleziono kolumny z numerem zamówienia. Wykryte nagłówki: " + " | ".join(s(x) for x in rows[0][:20]))
    if "Nazwa produktu" not in header_map:
        raise ValueError("Znaleziono numer zamówienia, ale nie znaleziono kolumny nazwy produktu.")

    headers = [s(x) for x in rows[header_row_index]]
    result = []
    for row_number, row in enumerate(rows[header_row_index + 1:], start=header_row_index + 2):
        if len(row) < len(headers):
            row = row + [""] * (len(headers) - len(row))
        item = {}
        for canonical, column_index in header_map.items():
            item[canonical] = s(row[column_index]) if column_index < len(row) else ""
        # Preserve all other columns for compatibility with future exports.
        for column_index, header in enumerate(headers):
            if header and header not in item and column_index < len(row):
                item[header] = s(row[column_index])
        item["_csv_row"] = row_number
        result.append(item)
    return result

def load_excel(path):
    ext=Path(path).suffix.lower()
    if ext==".xlsx":
        from openpyxl import load_workbook
        ws=load_workbook(path,read_only=True,data_only=True).active
        rows=list(ws.iter_rows(values_only=True))
    else:
        import xlrd
        sh=xlrd.open_workbook(path,on_demand=True).sheet_by_index(0)
        rows=[[sh.cell_value(r,c) for c in range(sh.ncols)] for r in range(sh.nrows)]
    hi=next((i for i,r in enumerate(rows) if "Nr zamówienia" in [s(x) for x in r]),None)
    if hi is None: raise ValueError("Nie znaleziono kolumny 'Nr zamówienia'.")
    headers=[s(x) for x in rows[hi]]
    out=[]
    for r in rows[hi+1:]:
        vals=[s(x) for x in r]
        if not any(vals): continue
        vals += [""]*max(0,len(headers)-len(vals))
        out.append(dict(zip(headers,vals[:len(headers)])))
    return out

class _SearchParser(HTMLParser):
    """Small standard-library parser for DuckDuckGo HTML search results."""
    def __init__(self):
        super().__init__(); self.items=[]; self._current=None; self._capture=None
    def handle_starttag(self, tag, attrs):
        attrs=dict(attrs)
        classes=attrs.get("class", "")
        if tag == "a" and "result__a" in classes:
            self._current={"title":"", "url":attrs.get("href", "")}
            self.items.append(self._current); self._capture="title"
        elif self._current is not None and tag in ("a", "div", "span") and "result__snippet" in classes:
            self._capture="snippet"
    def handle_endtag(self, tag):
        if tag == "a" and self._capture == "title": self._capture=None
        if tag in ("div", "span") and self._capture == "snippet": self._capture=None
    def handle_data(self, data):
        if self._current is not None and self._capture:
            key=self._capture
            self._current[key]=(self._current.get(key, "") + data).strip()

def search_product_web(query, limit=8):
    """Search public web results. Search results are suggestions, never auto-approved facts."""
    url="https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(query)
    req=urllib.request.Request(url, headers={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"})
    with urllib.request.urlopen(req, timeout=18) as response:
        html=response.read().decode("utf-8", "replace")
    parser=_SearchParser(); parser.feed(html)
    cleaned=[]
    for item in parser.items:
        link=item.get("url", "")
        if link.startswith("//"): link="https:"+link
        if "uddg=" in link:
            try: link=urllib.parse.parse_qs(urllib.parse.urlparse(link).query).get("uddg", [link])[0]
            except Exception: pass
        if link.startswith("http") and item.get("title"):
            cleaned.append({"title":item["title"], "url":link, "snippet":item.get("snippet", "")})
        if len(cleaned)>=limit: break
    return cleaned



class _PageTextParser(HTMLParser):
    """Extract visible text and product metadata from a product page."""
    def __init__(self):
        super().__init__(); self.parts=[]; self.meta={}; self._skip=0
    def handle_starttag(self, tag, attrs):
        attrs=dict(attrs)
        if tag in ("script", "style", "noscript"): self._skip += 1
        if tag == "meta":
            key=(attrs.get("property") or attrs.get("name") or "").lower()
            value=attrs.get("content", "")
            if key and value: self.meta[key]=value
    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self._skip: self._skip -= 1
    def handle_data(self, data):
        if not self._skip and data.strip(): self.parts.append(data.strip())

def _weight_candidates(text):
    """Return weights only when explicitly labelled as mass/weight, not capacity."""
    t=html.unescape(str(text or "")).replace("\xa0", " ")
    patterns=(
        r"(?:waga\s*(?:brutto|netto|produktu|opakowania)?|masa\s*(?:brutto|netto|produktu)?|weight)\s*[:：\-]?\s*(\d+(?:[.,]\d+)?)\s*(kg|g)\b",
        r"(?:gross\s*weight|net\s*weight)\s*[:：\-]?\s*(\d+(?:[.,]\d+)?)\s*(kg|g)\b",
    )
    found=[]
    for pat in patterns:
        for m in re.finditer(pat, t, re.I):
            value=float(m.group(1).replace(",", ".")); unit=m.group(2).lower()
            kg=value/1000 if unit=="g" else value
            if 0.001 <= kg <= 1000: found.append(round(kg,3))
    return found

def _fetch_product_page(url):
    if not url.startswith("https://") and not url.startswith("http://"): return ""
    req=urllib.request.Request(url, headers={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"})
    with urllib.request.urlopen(req, timeout=6) as response:
        raw=response.read(900000).decode("utf-8", "replace")
    parser=_PageTextParser(); parser.feed(raw)
    meta_text=" ".join(parser.meta.values())
    return html.unescape(" ".join(parser.parts) + " " + meta_text + " " + raw[:250000])

def research_product_weight(row):
    """Search Allegro first, then other public sources; save reliable weights automatically."""
    name=s(row.get("Nazwa produktu")); sku=s(row.get("SKU produktu")); ean=s(row.get("EAN produktu"))
    if not name: return None
    identity = f'"{ean}"' if ean else (f'"{sku}"' if sku else f'"{name}"')
    queries = [f'site:allegro.pl {identity} {name} waga']
    # Broaden only if Allegro did not provide a usable result.
    queries.append((f'{identity} {name} waga produktu' if ean or sku else f'"{name}" waga produktu'))
    key=sku or ("EAN:"+ean if ean else "NAME:"+name)
    all_results=[]; candidates=[]
    for query in queries:
        try: results=search_product_web(query, limit=8)
        except Exception: results=[]
        for result in results:
            if result.get("url") not in {x.get("url") for x in all_results}:
                all_results.append(result)
        for result in results[:8]:
            url=result.get("url", "")
            try: page=_fetch_product_page(url)
            except Exception: page=result.get("snippet", "")
            combined=(result.get("title", "") + " " + result.get("snippet", "") + " " + page)
            # Exact barcode is the strongest identity check when available.
            if ean and ean not in combined:
                continue
            # Allegro listing titles often carry the quantity (e.g. 5L, 500ml, 1kg)
            # even when the page does not label it as a separate "weight" field.
            title_amount=volume_from_name(result.get("title", ""))
            if title_amount is not None:
                candidates.append((title_amount,url,result.get("title", ""),"tytuł oferty"))
            for weight in _weight_candidates(combined):
                candidates.append((weight,url,result.get("title", ""),"jawna waga na stronie"))
        # If Allegro has produced a strong exact-EAN result, don't dilute it with unrelated pages.
        if candidates and ean:
            break
    c=db(); c.execute("UPDATE product_research SET results_json=?,last_searched=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP WHERE product_key=?",(json.dumps(all_results,ensure_ascii=False),key)); c.commit(); c.close()
    if not candidates: return None
    if ean:
        chosen=candidates[0]
        confidence="dokładny EAN + waga/pojemność z oferty lub strony"
    else:
        # Without EAN, require two independent domains to agree on the same weight.
        buckets={}
        for item in candidates:
            w,u,title,kind=item; host=urllib.parse.urlparse(u).netloc.lower()
            if host: buckets.setdefault(host,[]).append(item)
        chosen_group=None
        for item in candidates:
            agreeing=[host for host,items in buckets.items() if any(abs(x[0]-item[0]) <= max(0.05,item[0]*0.05) for x in items)]
            if len(agreeing)>=2:
                chosen_group=[x for x in candidates if abs(x[0]-item[0]) <= max(0.05,item[0]*0.05)]
                break
        if not chosen_group: return None
        chosen=chosen_group[0]; confidence="zgodność wagi w dwóch niezależnych źródłach"
    weight,url,title,kind=chosen
    # Store only weight; dimensions remain unknown unless separately verified.
    c=db()
    values=(sku,ean,name,weight,url,title,1,"Automatycznie znaleziono: "+confidence,key)
    c.execute("UPDATE products SET sku=?,ean=?,name=?,unit_weight=?,source_url=?,source_title=?,verified=1,weight_note=?,updated_at=CURRENT_TIMESTAMP WHERE product_key=?",values)
    if c.rowcount == 0:
        c.execute("INSERT INTO products(product_key,sku,ean,name,unit_weight,source_url,source_title,verified,weight_note,updated_at) VALUES(?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)",(key,sku,ean,name,weight,url,title,1,"Automatycznie znaleziono: "+confidence))
    c.execute("UPDATE product_research SET status='approved',updated_at=CURRENT_TIMESTAMP WHERE product_key=?",(key,)); c.commit(); c.close()
    return {"weight":weight,"source":url,"confidence":confidence}


def enqueue_product_research(row):
    name=s(row.get("Nazwa produktu")); sku=s(row.get("SKU produktu")); ean=s(row.get("EAN produktu"))
    if not name: return False
    key=sku or ("EAN:"+ean if ean else "NAME:"+name)
    c=db()
    exists=c.execute("SELECT 1 FROM products WHERE product_key=? OR (?<>'' AND ean=?) LIMIT 1",(key,ean,ean)).fetchone()
    if not exists:
        c.execute("""INSERT INTO product_research(product_key,sku,ean,name,status)
                     VALUES(?,?,?,?,'pending') ON CONFLICT(product_key) DO UPDATE SET
                     sku=CASE WHEN excluded.sku<>'' THEN excluded.sku ELSE product_research.sku END,
                     ean=CASE WHEN excluded.ean<>'' THEN excluded.ean ELSE product_research.ean END,
                     name=excluded.name, updated_at=CURRENT_TIMESTAMP""",(key,sku,ean,name))
    c.commit(); c.close()
    return not bool(exists)

def get_saved_product(row):
    sku=s(row.get("SKU produktu")); ean=s(row.get("EAN produktu"))
    key=sku or ("EAN:"+ean if ean else "NAME:"+s(row.get("Nazwa produktu")))
    c=db()
    found=c.execute("SELECT unit_weight,length_cm,width_cm,height_cm FROM products WHERE product_key=?",(key,)).fetchone()
    if not found and ean:
        found=c.execute("SELECT unit_weight,length_cm,width_cm,height_cm FROM products WHERE ean=? AND ean<>'' LIMIT 1",(ean,)).fetchone()
    c.close()
    vol=volume_from_name(s(row.get("Nazwa produktu")))
    if found:
        # An explicit mass/capacity in the current title takes precedence over
        # the saved per-unit value. This also handles pack titles such as 12x500ml.
        weight = vol if vol is not None else found[0]
        source = "waga/pojemność odczytana z nazwy" if vol is not None else ("zapisana w bazie" if found[0] is not None else "brak wagi")
        return weight, found[1], found[2], found[3], source
    return vol, None, None, None, ("szacunek z pojemności" if vol is not None else "brak wagi")


def automatic_inpost_guess(group):
    """Always return an A/B/C estimate when exact product dimensions are missing.
    The estimate is deliberately editable and the user's correction is learned.
    """
    items = group.get("items", [])
    names = [str(it.get("name", "")).lower() for it in items]
    # User-provided pattern: grease cartons and individual grease tubes are usually B.
    if any("smar" in name or "grease" in name for name in names):
        return "B", "szacunek: smary zwykle B"
    total_volume = 0.0
    found_volume = False
    for it in items:
        amount = it.get("unit")
        if amount is not None:
            total_volume += float(amount) * float(it.get("qty", 0) or 0)
            found_volume = True
    total_weight = float(group.get("weight", 0) or 0)
    if found_volume and total_volume >= 8.0:
        return "C", "szacunek: łączna rozpoznana pojemność co najmniej 8 l"
    if total_weight >= 15.0 or (found_volume and total_volume >= 12.0):
        return "C", "szacunek orientacyjny: duża masa lub pojemność"
    if found_volume and total_volume <= 0.5 and total_weight <= 1.5 and len(items) <= 2:
        return "A", "szacunek orientacyjny: małe, lekkie produkty"
    if found_volume and total_volume <= 2.0 and total_weight <= 3.0 and len(items) == 1:
        return "B", "szacunek orientacyjny: pojedynczy produkt"
    return "B", "szacunek domyślny: B; popraw jeśli będzie trzeba"


def carrier_family(delivery):
    d=(delivery or "").lower()
    return "inpost" if "inpost" in d else "other"

def composition_signature(group):
    # Signature is stable across order IDs and based on SKU/EAN/name key plus quantity.
    parts=[]
    for it in group.get("items",[]):
        qty=round(float(it.get("qty",0)),3)
        parts.append((str(it.get("key") or it.get("sku") or it.get("ean") or it.get("name")),qty))
    parts.sort()
    return json.dumps(parts,ensure_ascii=False,separators=(",",":"))

def remember_decision(group, order_id):
    c=db()
    c.execute("""INSERT INTO learning_examples(carrier_family,composition_signature,chosen_dimension,order_id)
                 VALUES(?,?,?,?)""",
              (carrier_family(group.get("delivery")),composition_signature(group),group.get("dimension",""),order_id))
    c.commit(); c.close()

def learned_decision(group):
    c=db()
    row=c.execute("""SELECT chosen_dimension, COUNT(*) AS n
                     FROM learning_examples
                     WHERE carrier_family=? AND composition_signature=?
                     GROUP BY chosen_dimension ORDER BY n DESC, MAX(created_at) DESC LIMIT 1""",
                  (carrier_family(group.get("delivery")),composition_signature(group))).fetchone()
    c.close()
    return row[0] if row else None


# Local bridge: the Chrome extension talks only to this local application.
BRIDGE_QUEUE = queue.Queue()
BRIDGE_TOKEN = None

class BridgeHandler(__import__("http.server").server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def _headers(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Apilo-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
    def do_OPTIONS(self):
        self._headers()
    def do_GET(self):
        self._headers()
        if self.path.startswith("/next"):
            try:
                cmd = BRIDGE_QUEUE.get_nowait()
            except queue.Empty:
                cmd = None
            self.wfile.write(json.dumps(cmd).encode("utf-8"))
        elif self.path.startswith("/health"):
            self.wfile.write(b'{"ok":true}')
        else:
            self.wfile.write(b'{}')
    def do_POST(self):
        self._headers()
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")
        if self.path.startswith("/result"):
            app = getattr(self.server, "app", None)
            if app:
                app.root.after(0, lambda p=payload: app.bridge_result(p))
            self.wfile.write(b'{"ok":true}')
        elif self.path.startswith("/frame-status"):
            app = getattr(self.server, "app", None)
            if app:
                app.last_frame_status = payload
                app.root.after(0, lambda p=payload: app.show_frame_status(p))
            self.wfile.write(b'{"ok":true}')
        else:
            self.wfile.write(b'{}')

def start_bridge(app):
    try:
        server = __import__("http.server").server.ThreadingHTTPServer(("127.0.0.1", 8765), BridgeHandler)
        server.daemon_threads = True
        server.app = app
        threading.Thread(target=server.serve_forever, daemon=True).start()
        app.bridge_server = server
        return True
    except OSError:
        app.bridge_server = None
        return False


class RoundedButton(ctk.CTkButton):
    """Premium rounded action button with native CustomTkinter hover handling."""
    def __init__(self, master, text, command, width=150, height=42,
                 bg_color="#5865F2", hover_color="#4752C4",
                 pressed_color="#3C45A5", text_color="#FFFFFF",
                 font=("Aptos", 13, "bold"), radius=12):
        family, size, *weight = font
        ctk_font = ctk.CTkFont(family=family, size=size,
                               weight=(weight[0] if weight else "bold"))
        super().__init__(
            master, text=text, command=command, width=width, height=height,
            corner_radius=radius, border_width=0, fg_color=bg_color,
            hover_color=hover_color, text_color=text_color, font=ctk_font,
            bg_color="#2B2D31", anchor="center", state="normal", hover=True
        )
        self._pressed_color = pressed_color
        self.bind("<ButtonPress-1>", self._on_button_press, add="+")
        self.bind("<ButtonRelease-1>", self._on_button_release, add="+")

    def _on_button_press(self, _event):
        self.configure(fg_color=self._pressed_color)

    def _on_button_release(self, _event):
        if self.winfo_exists():
            self.after(40, lambda: self.configure(
                fg_color=self._hover_color if self.winfo_exists() else self._fg_color
            ))


class App:
    def __init__(self, root):
        self.root=root
        root.title("PackPilot")
        # Keep the legacy data folder (ApiloAutomat) so existing product weights
        # and learned rules are preserved when upgrading to PackPilot.
        try:
            if sys.platform == "darwin":
                icon_path = bundled_resource_path("PackPilot.png")
                if icon_path.exists():
                    self._app_icon = tk.PhotoImage(file=str(icon_path))
                    root.iconphoto(True, self._app_icon)
            else:
                icon_path = bundled_resource_path("PackPilot.ico")
                if icon_path.exists():
                    root.iconbitmap(str(icon_path))
        except Exception:
            pass
        root.geometry("1440x820")
        root.minsize(1050, 620)
        root.configure(bg="#111820")
        self.orders={}; self.order_ids=[]; self.chrome_match=None
        self.checked_orders=set()
        self.select_all_var=tk.BooleanVar(value=False)
        self.selected_carriers={"Wszystkie"}
        self.carrier_vars={}
        self.bridge_server = None
        self.last_frame_status = None
        self.progress_window = None
        self.progress_started_at = None
        self.progress_after_id = None
        self.progress_count = 0
        self.order_fill_status = {}
        self.order_errors = {}
        self.completed_orders = load_completed_orders()
        self.inflight_signatures = {}
        self.build()
        if not start_bridge(self):
            self.status.set("Nie można uruchomić lokalnego połączenia. Zamknij inne kopie programu i uruchom ponownie.")
        self.root.after(900, self.prepare_extension_once)

    def prepare_extension_once(self):
        source = bundled_resource_path("chrome_extension")
        target = APP_DIR / "chrome_extension"
        version_marker = APP_DIR / "extension_sync_version.txt"
        if not source.exists():
            self.status.set("Brak plików rozszerzenia Chrome w folderze programu.")
            return
        try:
            # IMPORTANT: always synchronize the packaged extension into the
            # persistent Chrome extension folder. Older builds copied it only
            # when the folder did not exist, so updates silently kept running
            # stale content.js forever.
            shutil.copytree(source, target, dirs_exist_ok=True)
            packaged_version = "50"
            previous_version = version_marker.read_text(encoding="utf-8").strip() if version_marker.exists() else ""
            version_marker.write_text(packaged_version, encoding="utf-8")
            if previous_version != packaged_version:
                messagebox.showinfo(
                    "Aktualizacja rozszerzenia Apilo",
                    "Pliki rozszerzenia zostały zaktualizowane.\n\n"
                    "Aby Chrome uruchomił nowy kod, otworzy się strona chrome://extensions.\n"
                    "Znajdź „Apilo Automat — połączenie” i kliknij ikonę Odśwież. "
                    "Nie wybieraj ponownie folderu, jeśli rozszerzenie jest już załadowane z folderu ApiloAutomat/chrome_extension.\n\n"
                    + ("Następnie wróć do Apilo i odśwież kartę Cmd+Shift+R." if sys.platform == "darwin"
                       else "Następnie wróć do Apilo i odśwież kartę Ctrl+F5.")
                )
                open_chrome_url("chrome://extensions")
                open_local_path(target)
                self.status.set("Rozszerzenie v44 skopiowane. Kliknij Odśwież przy „Apilo Automat — połączenie” w chrome://extensions.")
            else:
                self.status.set("Rozszerzenie v44 jest aktualne.")
        except Exception as e:
            self.status.set("Nie udało się zaktualizować rozszerzenia: " + str(e))


    def build(self):
        # ttkbootstrap provides a consistent modern dark theme while keeping
        # the existing ttk widgets and application logic intact.
        style = tb.Style()
        style.theme_use("darkly")
        bg = "#232428"
        panel = "#2B2D31"
        ink = "#F2F3F5"
        muted = "#B5BAC1"
        blue = "#5865F2"
        blue_dark = "#4752C4"
        teal = "#3BA55D"
        teal_dark = "#2D7D46"
        red = "#ED4245"
        red_dark = "#C03537"
        border = "#3F4147"

        style.configure("App.TFrame", background=bg)
        style.configure("Panel.TFrame", background=panel)
        style.configure("Title.TLabel", background=bg, foreground=ink,
                        font=("Aptos", 27, "bold"))
        style.configure("Subtitle.TLabel", background=bg, foreground=muted,
                        font=("Aptos", 10))
        style.configure("Section.TLabel", background=panel, foreground=ink,
                        font=("Aptos", 10, "bold"))
        style.configure("Hint.TLabel", background=panel, foreground=muted,
                        font=("Aptos", 9))
        style.configure("Status.TLabel", background="#203D36", foreground="#57F287",
                        font=("Aptos", 9), padding=(12, 9))
        style.configure("Primary.TButton", font=("Aptos", 10, "bold"),
                        foreground="#1B2632", background=blue, padding=(20, 11), borderwidth=0,
                        relief="flat")
        style.map("Primary.TButton",
                  background=[("active", blue_dark), ("pressed", blue_dark), ("disabled", "#465565")],
                  foreground=[("disabled", "#D5DEE7")])
        style.configure("Secondary.TButton", font=("Aptos", 10, "bold"),
                        foreground="#1B2632", background=teal, padding=(16, 10),
                        borderwidth=0, relief="flat")
        style.map("Secondary.TButton",
                  background=[("active", teal_dark), ("pressed", teal_dark), ("disabled", "#465565")],
                  foreground=[("disabled", "#D5DEE7")])
        style.configure("Danger.TButton", font=("Aptos", 10, "bold"),
                        foreground="#1B2632", background=red, padding=(15, 10),
                        borderwidth=0, relief="flat")
        style.map("Danger.TButton", background=[("active", red_dark), ("pressed", red_dark)],
                  foreground=[("active", "#FFFFFF"), ("pressed", "#FFFFFF")])
        style.configure("App.TCheckbutton", background=panel, foreground=ink,
                        font=("Aptos", 10), padding=(8, 5))
        style.map("App.TCheckbutton", background=[("active", panel)])
        # Carrier filters are true multi-select checkbuttons, not radio buttons.
        style.configure("Carrier.TCheckbutton", background=panel, foreground=ink,
                        font=("Aptos", 9, "bold"), padding=(9, 7), indicatorcolor="#1B2632")
        style.map("Carrier.TCheckbutton",
                  background=[("selected", "#263C4C"), ("active", "#223342")],
                  foreground=[("selected", blue), ("active", ink)])
        style.configure("Orders.Treeview", background="#2B2D31", fieldbackground="#2B2D31",
                        foreground=ink, rowheight=42, font=("Aptos", 10), borderwidth=0,
                        relief="flat")
        style.configure("Orders.Treeview.Heading", background="#383A40",
                        foreground="#DCE7F0", font=("Aptos", 10, "bold"),
                        padding=(9, 10), relief="flat")
        style.map("Orders.Treeview.Heading", background=[("active", "#314657"), ("pressed", "#263442")])
        style.map("Orders.Treeview",
                  background=[("selected", "#285267")],
                  foreground=[("selected", ink)])
        # Refined hover/focus states for controls that use the standard ttk styles.
        style.configure("TEntry", fieldbackground="#313338", foreground=ink,
                        insertcolor=ink, bordercolor=border, padding=7)
        style.map("TEntry", bordercolor=[("focus", blue)])
        style.configure("TCombobox", fieldbackground="#313338", foreground=ink,
                        background="#383A40", arrowcolor=blue, padding=6)
        style.map("TCombobox", fieldbackground=[("readonly", "#202D39"), ("focus", "#263442")],
                  foreground=[("readonly", ink)])
        style.configure("TNotebook", background=panel, borderwidth=0, tabmargins=(3, 4, 3, 0))
        style.configure("TNotebook.Tab", background="#313338", foreground=muted,
                        padding=(16, 9), font=("Aptos", 9, "bold"))
        style.map("TNotebook.Tab", background=[("selected", "#285267"), ("active", "#263C4C")],
                  foreground=[("selected", "#FFFFFF"), ("active", ink)])

        outer = ttk.Frame(self.root, style="App.TFrame", padding=(22, 18, 22, 16))
        outer.pack(fill="both", expand=True)

        header = ttk.Frame(outer, style="App.TFrame")
        header.pack(fill="x", pady=(0, 16))
        title_box = ttk.Frame(header, style="App.TFrame")
        title_box.pack(side="left", fill="x", expand=True)
        ttk.Label(title_box, text="PACKPILOT", style="Title.TLabel").pack(anchor="w")
        ttk.Label(title_box, text="Automatyczne obliczanie wagi i gabarytów • ręczna kontrola przed nadaniem",
                  style="Subtitle.TLabel").pack(anchor="w", pady=(3, 0))
        ttk.Label(header, text="LOKALNIE  •  BEZ TWORZENIA ETYKIET",
                  background=bg, foreground=blue, font=("Aptos", 8, "bold")).pack(side="right", anchor="center")

        actions = ttk.Frame(outer, style="Panel.TFrame", padding=(14, 13))
        actions.pack(fill="x", pady=(0, 12))
        RoundedButton(actions, text="＋  Dodaj plik", command=self.import_file,
                      width=160, height=48, font=("Aptos", 13, "bold"), radius=12,
                      bg_color="#287FA3", hover_color="#3698BE",
                      pressed_color="#216783", text_color="#FFFFFF").pack(side="left")
        RoundedButton(actions, text="✦  Generuj", command=self.fill_apilo,
                      width=150, height=48, font=("Aptos", 13, "bold"), radius=12,
                      bg_color="#19C6B4", hover_color="#35DCCB",
                      pressed_color="#109F93").pack(side="left", padx=(10, 16))
        ttk.Separator(actions, orient="vertical").pack(side="left", fill="y", padx=(0, 14))
        ttk.Checkbutton(actions, text="Zaznacz wszystkie", variable=self.select_all_var,
                        command=self.toggle_all, style="App.TCheckbutton").pack(side="left")
        RoundedButton(actions, text="Baza produktów", command=self.open_product_knowledge,
                      width=170, height=48, font=("Aptos", 12, "bold"), radius=12,
                      bg_color="#5865F2", hover_color="#7180FF",
                      pressed_color="#4752C4", text_color="#FFFFFF").pack(side="right", padx=(0, 10))
        RoundedButton(actions, text="Usuń zaznaczone", command=self.delete_checked,
                      width=190, height=48, font=("Aptos", 13, "bold"), radius=12,
                      bg_color="#C94F5D", hover_color="#E26774",
                      pressed_color="#A83D4A", text_color="#FFFFFF").pack(side="right")

        filters = ttk.Frame(outer, style="Panel.TFrame", padding=(14, 9))
        filters.pack(fill="x", pady=(0, 12))
        ttk.Label(filters, text="PRZEWOŹNIK:", style="Section.TLabel").pack(side="left", padx=(0, 12))
        for label in ("Wszystkie", "InPost", "Orlen", "DPD", "DHL", "One Allegro", "Pocztex"):
            var=tk.BooleanVar(value=(label=="Wszystkie"))
            self.carrier_vars[label]=var
            ttk.Checkbutton(filters, text=label, variable=var,
                            command=lambda name=label: self.on_carrier_filter(name),
                            style="Carrier.TCheckbutton").pack(side="left", padx=5)

        status_panel = ttk.Frame(outer, style="Panel.TFrame", padding=(0, 0))
        status_panel.pack(fill="x", pady=(0, 12))
        self.status = tk.StringVar(value=f"Baza lokalna: {DB_PATH}")
        ttk.Label(status_panel, textvariable=self.status, style="Status.TLabel").pack(fill="x")

        table_panel = ttk.Frame(outer, style="Panel.TFrame", padding=(12, 12, 12, 10))
        table_panel.pack(fill="both", expand=True)
        self.tabs = ttk.Notebook(table_panel)
        self.tabs.pack(fill="both", expand=True)
        active_tab = ttk.Frame(self.tabs, style="Panel.TFrame", padding=8)
        done_tab = ttk.Frame(self.tabs, style="Panel.TFrame", padding=8)
        self.tabs.add(active_tab, text="Zamówienia do obsłużenia")
        self.tabs.add(done_tab, text="Wykonane / uzupełnione")
        cols=("check","order","delivery","products","weight","dimension","status")
        self.tree_style = style
        self.tree = self.create_orders_tree(active_tab, cols, active=True)
        self.completed_tree = self.create_orders_tree(done_tab, cols, active=False)
        done_actions=ttk.Frame(done_tab, style="Panel.TFrame")
        done_actions.pack(fill="x", pady=(8,0))
        ttk.Label(done_actions, text="To archiwum jest lokalne — nie oznacza fizycznego nadania paczki.",
                  style="Hint.TLabel").pack(side="left")
        RoundedButton(done_actions, text="Przywróć do głównych",
                      command=self.restore_completed_selected, width=194,
                      bg_color="#287FA3", hover_color="#3698BE",
                      pressed_color="#216783", text_color="#FFFFFF").pack(side="right")

        footer = ttk.Frame(outer, style="App.TFrame")
        footer.pack(fill="x", pady=(11, 0))
        ttk.Label(footer, text="Dane klientów są pomijane. Baza produktów i poprawek pozostaje na tym komputerze.",
                  style="Subtitle.TLabel").pack(side="left")
        ttk.Label(footer, text="NADANIE I ETYKIETY ZAWSZE ZATWIERDZASZ SAM",
                  background=bg, foreground="#E9B86C",
                  font=("Aptos", 8, "bold")).pack(side="right")

    def create_orders_tree(self, parent, cols, active=True):
        labels={"check":"□","order":"Nr zamówienia","delivery":"Dostawa",
                "products":"Produkty w zamówieniu","weight":"Waga (kg)",
                "dimension":"Gabaryt","status":"Status"}
        widths={"check":42,"order":145,"delivery":190,"products":620,
                "weight":105,"dimension":105,"status":165}
        wrap=ttk.Frame(parent, style="Panel.TFrame")
        wrap.pack(fill="both", expand=True)
        tree=ttk.Treeview(wrap, columns=cols, show="headings", height=18, style="Orders.Treeview")
        for tag, bg, fg in [
            ("checked_order","#176E88","#FFFFFF"),
            ("fill_success","#214438","#8FE0B0"),
            ("fill_error","#4A2932","#FF9AA5"),
            ("product_detail","#2B2D31","#A8B8C7"),
            ("product_success","#214438","#9ADBB2"),
            ("product_error","#4A2932","#FFADB4"),
            ("order_hover","#36566B","#FFFFFF")]:
            tree.tag_configure(tag, background=bg, foreground=fg)
        for col in cols:
            tree.heading(col, text=labels[col])
            tree.column(col, width=widths[col], anchor="w", stretch=(col == "products"))
        tree.column("check", anchor="center", stretch=False)
        if not active:
            tree.column("check", width=1, minwidth=1, stretch=False)
        tree.pack(side="left", fill="both", expand=True)
        scrollbar=ttk.Scrollbar(wrap, orient="vertical", command=tree.yview)
        scrollbar.pack(side="right", fill="y")
        tree.configure(yscrollcommand=scrollbar.set)
        # Hover całego zamówienia: nagłówek i wszystkie linie produktów podświetlają się razem.
        if not hasattr(self, "_hovered_order_groups"):
            self._hovered_order_groups = {}
        tree.bind("<Motion>", lambda event, t=tree: self._on_order_tree_hover(event, t), add="+")
        tree.bind("<Leave>", lambda event, t=tree: self._clear_order_tree_hover(t), add="+")
        if active:
            tree.bind("<Double-1>", lambda e: self.edit_selected())
            tree.bind("<Button-1>", self.on_tree_click, add="+")
        return tree

    def _clear_order_tree_hover(self, tree):
        previous = getattr(self, "_hovered_order_groups", {}).pop(str(tree), None)
        if not previous:
            return
        for iid in previous:
            try:
                if tree.exists(iid):
                    tags = tuple(tag for tag in tree.item(iid, "tags") if tag != "order_hover")
                    tree.item(iid, tags=tags)
            except Exception:
                pass

    def _on_order_tree_hover(self, event, tree):
        iid = tree.identify_row(event.y)
        # Each order is now represented by exactly one Treeview row.
        group = iid
        key = str(tree)
        previous = getattr(self, "_hovered_order_groups", {}).get(key, [])
        if group and group == (previous[0] if previous else None):
            return
        self._clear_order_tree_hover(tree)
        if not group or not tree.exists(group):
            return
        members = [group]
        for member in members:
            tags = tuple(tag for tag in tree.item(member, "tags") if tag != "order_hover")
            tree.item(member, tags=tags + ("order_hover",))
        self._hovered_order_groups[key] = members

    def restore_completed_selected(self):
        selected=self.completed_tree.selection()
        if not selected:
            messagebox.showinfo("Wybierz zamówienie", "Zaznacz zamówienie w archiwum.")
            return
        restored=0
        for iid in selected:
            entry=self.completed_orders.get(iid)
            if not entry: continue
            oid=entry["id"]
            order=entry["order"]
            # Explicit restore removes the success marker for this revision.
            c=db(); c.execute("DELETE FROM order_processing WHERE record_id=?",(iid,)); c.commit(); c.close()
            self.orders[oid]=order
            self.order_fill_status.pop(oid,None)
            self.order_errors.pop(oid,None)
            self.completed_orders.pop(iid,None)
            restored+=1
        self.refresh()
        self.status.set(f"Przywrócono {restored} zamówień do głównej listy.")

    def open_product_knowledge(self):
        win=tk.Toplevel(self.root); win.title("PackPilot – Baza wiedzy produktów"); win.geometry("1120x720"); win.minsize(900,600)
        win.configure(bg="#232428")
        ttk.Label(win,text="BAZA WIEDZY PRODUKTÓW",font=("Aptos",18,"bold")).pack(anchor="w",padx=16,pady=(14,2))
        ttk.Label(win,text="Nowe produkty są automatycznie wyszukiwane w internecie. Wiarygodnie potwierdzona waga jest zapisywana bez pytania. Jeśli nie ma pewnych danych, produkt pozostaje do sprawdzenia.",wraplength=1050).pack(anchor="w",padx=16,pady=(0,10))
        body=ttk.Frame(win); body.pack(fill="both",expand=True,padx=12,pady=8)
        left=ttk.Frame(body); left.pack(side="left",fill="y",padx=(0,10))
        right=ttk.Frame(body); right.pack(side="left",fill="both",expand=True)
        tree=ttk.Treeview(left,columns=("name","ean"),show="headings",height=22)
        tree.heading("name",text="Produkt do sprawdzenia"); tree.column("name",width=300)
        tree.heading("ean",text="EAN"); tree.column("ean",width=125)
        tree.pack(fill="y",expand=True)
        current={"key":None,"results":[]}
        def refresh():
            tree.delete(*tree.get_children())
            c=db(); rows=c.execute("SELECT product_key,name,ean,status FROM product_research WHERE status<>'approved' ORDER BY updated_at DESC").fetchall(); c.close()
            for key,name,ean,status in rows: tree.insert("","end",iid=key,values=(name,ean or ""))
            if rows: tree.selection_set(rows[0][0]); load_selected()
            else: clear_fields()
        name_var=tk.StringVar(); sku_var=tk.StringVar(); ean_var=tk.StringVar(); query_var=tk.StringVar()
        weight_var=tk.StringVar(); l_var=tk.StringVar(); w_var=tk.StringVar(); h_var=tk.StringVar(); note_var=tk.StringVar()
        source_var=tk.StringVar(value="Źródło: nie wybrano")
        ttk.Label(right,text="Produkt",font=("Aptos",11,"bold")).pack(anchor="w")
        ttk.Label(right,textvariable=name_var,wraplength=730,font=("Aptos",11)).pack(anchor="w",pady=(2,8))
        fields=ttk.Frame(right); fields.pack(fill="x")
        for label,var,width in [("SKU",sku_var,22),("EAN",ean_var,22),("Zapytanie internetowe",query_var,62)]:
            row=ttk.Frame(fields); row.pack(fill="x",pady=2); ttk.Label(row,text=label,width=22).pack(side="left"); ttk.Entry(row,textvariable=var,width=width).pack(side="left",fill="x",expand=True)
        search_btn=ttk.Button(right,text="Szukaj w internecie",command=lambda: run_search()); search_btn.pack(anchor="w",pady=7)
        ttk.Label(right,text="Wyniki wyszukiwania – wybierz źródło, które potwierdza produkt:",font=("Aptos",10,"bold")).pack(anchor="w")
        results=ttk.Treeview(right,columns=("title","url"),show="headings",height=7)
        results.heading("title",text="Wynik"); results.column("title",width=320)
        results.heading("url",text="Adres źródła"); results.column("url",width=380)
        results.pack(fill="x",pady=(4,8))
        ttk.Label(right,text="Dane produktu do zapisania (waga może być zaokrąglona):",font=("Aptos",10,"bold")).pack(anchor="w")
        data=ttk.Frame(right); data.pack(fill="x",pady=5)
        for label,var in [("Waga kg",weight_var),("Długość cm",l_var),("Szerokość cm",w_var),("Wysokość cm",h_var)]:
            col=ttk.Frame(data); col.pack(side="left",padx=(0,12)); ttk.Label(col,text=label).pack(anchor="w"); ttk.Entry(col,textvariable=var,width=12).pack(anchor="w")
        ttk.Label(right,text="Notatka (np. waga zaokrąglona / opakowanie producenta)").pack(anchor="w")
        ttk.Entry(right,textvariable=note_var).pack(fill="x",pady=(2,6))
        ttk.Label(right,textvariable=source_var,wraplength=730).pack(anchor="w",pady=3)
        def clear_fields():
            current["key"]=None; current["results"]=[]
            for v in (name_var,sku_var,ean_var,query_var,weight_var,l_var,w_var,h_var,note_var): v.set("")
            source_var.set("Źródło: nie wybrano"); results.delete(*results.get_children())
        def load_selected(_event=None):
            sel=tree.selection()
            if not sel: return
            key=sel[0]; c=db(); row=c.execute("SELECT product_key,sku,ean,name,results_json FROM product_research WHERE product_key=?",(key,)).fetchone(); c.close()
            if not row:return
            current["key"]=row[0]; sku_var.set(row[1] or ""); ean_var.set(row[2] or ""); name_var.set(row[3]); query_var.set(" ".join(x for x in [row[3],row[2],row[1]] if x))
            current["results"]=json.loads(row[4] or "[]"); results.delete(*results.get_children())
            for i,item in enumerate(current["results"]): results.insert("","end",iid=str(i),values=(item.get("title",""),item.get("url","")))
            weight_var.set(""); l_var.set(""); w_var.set(""); h_var.set(""); note_var.set(""); source_var.set("Źródło: wybierz wynik powyżej")
        def run_search():
            if not current["key"]: return
            query=query_var.get().strip() or name_var.get().strip()
            search_btn.configure(state="disabled",text="Wyszukiwanie…")
            def worker():
                try: found=search_product_web(query)
                except Exception as exc: found=exc
                def done():
                    search_btn.configure(state="normal",text="Szukaj w internecie")
                    if isinstance(found,Exception): messagebox.showerror("Wyszukiwanie",f"Nie udało się wyszukać produktu. Sprawdź połączenie z internetem.\n\n{found}",parent=win); return
                    current["results"]=found; results.delete(*results.get_children())
                    for i,item in enumerate(found): results.insert("","end",iid=str(i),values=(item.get("title",""),item.get("url","")))
                    c=db(); c.execute("UPDATE product_research SET results_json=?,last_searched=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP WHERE product_key=?",(json.dumps(found,ensure_ascii=False),current["key"])); c.commit(); c.close()
                    if not found: messagebox.showinfo("Wyszukiwanie","Nie znaleziono wyników. Możesz zmienić zapytanie.",parent=win)
                self.root.after(0,done)
            threading.Thread(target=worker,daemon=True).start()
        def choose_result(_event=None):
            sel=results.selection()
            if not sel:return
            item=current["results"][int(sel[0])]; source_var.set("Źródło: "+item.get("title","")+" | "+item.get("url",""))
            try: webbrowser.open(item.get("url",""))
            except Exception: pass
        results.bind("<<TreeviewSelect>>",choose_result)
        def save_product():
            if not current["key"]: return
            try:
                weight=float(weight_var.get().replace(",","."))
                dims=[float(v.get().replace(",",".")) if v.get().strip() else None for v in (l_var,w_var,h_var)]
                if weight<=0 or any(v is not None and v<=0 for v in dims): raise ValueError()
            except Exception:
                messagebox.showerror("Nieprawidłowe dane","Wpisz dodatnią wagę w kg. Wymiary są opcjonalne, ale jeśli je podajesz, wszystkie muszą być dodatnie.",parent=win); return
            sel=results.selection(); chosen=current["results"][int(sel[0])] if sel else {}
            c=db()
            values=(sku_var.get().strip(),ean_var.get().strip(),name_var.get(),weight,*dims,chosen.get("url",""),chosen.get("title",""),note_var.get().strip(),current["key"])
            c.execute("UPDATE products SET sku=?,ean=?,name=?,unit_weight=?,length_cm=?,width_cm=?,height_cm=?,source_url=?,source_title=?,verified=1,weight_note=?,updated_at=CURRENT_TIMESTAMP WHERE product_key=?",values)
            if c.rowcount == 0:
                c.execute("INSERT INTO products(product_key,sku,ean,name,unit_weight,length_cm,width_cm,height_cm,source_url,source_title,verified,weight_note,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,1,?,CURRENT_TIMESTAMP)",
                    (current["key"],sku_var.get().strip(),ean_var.get().strip(),name_var.get(),weight,*dims,chosen.get("url",""),chosen.get("title",""),note_var.get().strip()))
            c.execute("UPDATE product_research SET status='approved',updated_at=CURRENT_TIMESTAMP WHERE product_key=?",(current["key"],)); c.commit(); c.close()
            messagebox.showinfo("Zapisano produkt","Produkt został zapisany. Przy kolejnych importach PackPilot użyje tych danych automatycznie.",parent=win); refresh()
        buttons=ttk.Frame(right); buttons.pack(fill="x",pady=8)
        ttk.Button(buttons,text="Otwórz wybrane źródło",command=lambda: choose_result()).pack(side="left")
        ttk.Button(buttons,text="Zatwierdź i zapisz produkt",command=save_product).pack(side="right")
        tree.bind("<<TreeviewSelect>>",load_selected)
        refresh()

    def import_file(self):
        p=filedialog.askopenfilename(filetypes=[("Eksport Apilo","*.csv *.xls *.xlsx"),("Wszystkie pliki","*.*")])
        if not p:return
        try:
            ext=Path(p).suffix.lower()
            rows=load_csv(p) if ext==".csv" else load_excel(p)
            groups={}
            skipped_no_id=0
            skipped_no_product=0
            for r in rows:
                oid=s(r.get("Nr zamówienia")); name=s(r.get("Nazwa produktu"))
                if not oid:
                    skipped_no_id += 1
                    continue
                if not name:
                    skipped_no_product += 1
                    continue
                sku=s(r.get("SKU produktu")); ean=s(r.get("EAN produktu"))
                # First use an amount already present in the product title.
                # Only products with no explicit kg/g/L/ml value are sent to web search.
                title_weight = volume_from_name(name)
                if title_weight is not None:
                    is_new_product = False
                else:
                    is_new_product = enqueue_product_research(r)
                    if is_new_product:
                        # Search automatically only when the title does not provide
                        # a usable weight/capacity. Uncertain results are not guessed.
                        try:
                            researched = research_product_weight(r)
                        except Exception:
                            researched = None
                        if researched:
                            is_new_product = False
                qty=num(r.get("Ilość produktu"),1)
                unit, length, width, height, source=get_saved_product(r)
                # Apilo shipment weight fields are expressed in kg and handled to
                # three decimal places (0.001 kg = 1 g). A 0.1 g value becomes
                # 0.000 kg after formatting and is rejected as an empty/zero weight.
                # Therefore the smallest representable non-zero fallback is 1 g.
                # Apply it to tiny accessories and otherwise unrecognized products.
                normalized_product = unicodedata.normalize("NFKD", name.lower())
                normalized_product = "".join(ch for ch in normalized_product if not unicodedata.combining(ch))
                normalized_product = re.sub(r"[^a-z0-9]+", " ", normalized_product).strip()
                tiny_item_patterns = (
                    r"\bzawieszk", r"\bwunder baum\b", r"\brekawiczk",
                    r"\bgloves?\b", r"\bszpachel", r"\bszczotk",
                    r"\brecznik", r"\bmikrofibr", r"\bsnieg",
                )
                parsed_amounts = re.findall(r"(?<![0-9])([0-9]+(?:[.,][0-9]+)?)\s*(kg|g|ml|l)\b", name.lower())
                has_carton_pack = ("karton" in normalized_product and package_multiplier_from_name(name) > 1)
                has_real_400g_or_more = any(float(v.replace(",", ".")) >= 100 for v, u in parsed_amounts if u in ("g", "ml")) or any(float(v.replace(",", ".")) >= 0.1 for v, u in parsed_amounts if u in ("kg", "l"))
                is_tiny_named = any(re.search(pattern, normalized_product) for pattern in tiny_item_patterns)
                if has_carton_pack and unit is not None:
                    source = "waga przeliczona z liczby sztuk w kartonie"
                elif (is_tiny_named or is_tiny_scent_name(name)) and title_weight is None and not has_real_400g_or_more:
                    unit = 0.1
                    source = "reguła sklepu: drobny produkt — 0,1 kg/szt."
                elif unit is None:
                    unit = 0.1 if is_small_accessory_name(name) else 0.001
                    source = "waga domyślna drobnego produktu: 0,1 kg/szt." if unit == 0.1 else "waga domyślna: 0,001 kg"
                # A title such as "Woda demineralizowana 4x5L" describes
                # one sold set containing four physical 5 L containers. Some
                # product records store 5 kg per container, others 20 kg for
                # the complete set; normalize both to the complete set weight.
                liquid_count_line = liquid_container_count_4_5l(name, qty)
                ordered_line_qty = max(float(qty or 1), 1.0)
                containers_per_set = liquid_count_line / ordered_line_qty if liquid_count_line else 0
                if unit is not None and containers_per_set > 1 and unit < containers_per_set * 4:
                    unit *= containers_per_set
                    source = "waga zestawu 4–5 L przeliczona z liczby kanistrów"
                # Price is used only as a corroborating shop rule for 400 g grease offers.
                # Apilo exports may label it differently, so inspect normalized row headers.
                grease_price = ""
                for price_key, price_value in r.items():
                    normalized_price_key = normalize_header(price_key)
                    if normalized_price_key in {"cena produktu", "cena", "price", "unit price", "cena brutto", "wartosc produktu", "wartosc brutto"}:
                        grease_price = s(price_value)
                        break
                grease_pack = grease_400g_pack_count(name, grease_price)
                if grease_pack is not None:
                    # The CSV quantity is the number of sold offers; each offer is
                    # one cartridge, one 12-pack carton, or two cartons (24).
                    unit = 0.4 * grease_pack
                    source = f"reguła sklepu: smar 400 g, cena {grease_price} zł = {grease_pack} kartuszy/ofertę"
                special_skydd_total = diesel_skydd_carton_total_weight(name, qty)
                if special_skydd_total is not None:
                    # recalc() multiplies unit by order quantity, so store a per-line
                    # value that yields the requested total (12 kg for one carton,
                    # 20 kg for two or more cartons).
                    unit = special_skydd_total / max(qty, 1)
                    source = "reguła sklepu: Diesel Skydd karton x12"
                else:
                    individual_skydd_total = diesel_skydd_individual_total_weight(name, qty)
                    if individual_skydd_total is not None:
                        unit = individual_skydd_total / max(qty, 1)
                        source = "reguła sklepu: Diesel Skydd 1L — 1 kg na butelkę"
                key=sku or ("EAN:"+ean if ean else "NAME:"+name)
                g=groups.setdefault(oid,{"delivery":s(r.get("Nazwa wysyłki")),"items":[],"weight":0.0,"unknown":False,"dimension":"DO USTALENIA","parcel_dims":None})
                # Do not store any customer name, address, phone or email.
                g["items"].append({"key":key,"sku":sku,"ean":ean,"name":name,"qty":qty,"unit":unit,"length":length,"width":width,"height":height,"source":source,"price":grease_price,"knowledge_pending":False})
            if not groups:
                raise ValueError(
                    f"Nie udało się utworzyć żadnego zamówienia z {len(rows)} wierszy CSV. "
                    f"Pominięto: {skipped_no_id} bez numeru zamówienia, "
                    f"{skipped_no_product} bez nazwy produktu. "
                    "Bieżąca lista zamówień nie została zmieniona."
                )
            for oid,g in groups.items():
                self.recalc(g)
                remembered=learned_decision(g)
                if remembered:
                    # InPost dimensions are recalculated from the current explicit
                    # rules on every import; stale learned values must not override them.
                    if carrier_family(g["delivery"]) == "inpost":
                        pass
                    else:
                        g["dimension"] = remembered
                        g["learned"] = True
            # Every import is a new work session. Historical success records remain
            # visible in the archive, but must NEVER remove orders from a newly imported
            # file. Each imported order starts in the active queue and must be processed
            # and verified again before it can be archived in this session.
            active=dict(groups)
            for oid in active:
                self.order_fill_status.pop(oid,None)
                self.order_errors.pop(oid,None)
            self.orders=active; self.checked_orders.clear(); self.select_all_var.set(False); self.refresh()
            multi = [(oid, g["multi_label_count"], g.get("multi_reason", "")) for oid,g in active.items() if g.get("multi_label_count",0) > 1]
            self.status.set(
                f"Wczytano {len(groups)} zamówień z {len(rows)} wierszy: "
                f"{len(active)} do obsłużenia. Poprzednie statusy nie blokują ponownego importu. "
                f"Pominięto {skipped_no_id} wierszy bez numeru i {skipped_no_product} bez produktu."
            )
            # New products are researched in the background of import logic; no
            # approval window is opened and unresolved products do not block Apilo.
            if multi:
                details = "\n".join(f"{oid}: szacunkowo {count} paczki — {reason}" for oid,count,reason in multi)
                self.show_professional_dialog("Wymagana dodatkowa paczka", "Zamówienie przekracza limit jednej paczki. PackPilot nie utworzy kolejnej przesyłki.", details, "Waga wpisywana do jednej paczki InPost nie przekroczy 20 kg. Dodatkową paczkę utwórz ręcznie w Apilo.", icon="warning")
        except Exception as e: messagebox.showerror("Błąd importu",str(e))

    def show_professional_dialog(self, title, lead, details, footer, icon="info"):
        win=tk.Toplevel(self.root)
        win.title(title); win.transient(self.root); win.resizable(False, False)
        win.configure(bg="#F4F7FB")
        win.grab_set()
        outer=tk.Frame(win,bg="#F4F7FB",padx=22,pady=18); outer.pack(fill="both",expand=True)
        accent="#D97706" if icon=="warning" else "#2563EB"
        head=tk.Frame(outer,bg="#F4F7FB"); head.pack(fill="x",pady=(0,12))
        tk.Label(head,text="!" if icon=="warning" else "i",font=("Aptos",15,"bold"),fg="white",bg=accent,width=2,height=1).pack(side="left",padx=(0,11))
        tk.Label(head,text=title,font=("Aptos",13,"bold"),fg="#17365D",bg="#F4F7FB").pack(side="left",anchor="w")
        tk.Label(outer,text=lead,font=("Aptos",10),fg="#24364B",bg="#F4F7FB",wraplength=520,justify="left").pack(fill="x",anchor="w",pady=(0,10))
        if details:
            panel=tk.Frame(outer,bg="#EAF2FC",padx=12,pady=10,highlightthickness=1,highlightbackground="#D2E1F5")
            panel.pack(fill="x",pady=(0,10))
            tk.Label(panel,text=details,font=("Aptos",10),fg="#164E8A",bg="#EAF2FC",justify="left",wraplength=510).pack(anchor="w")
        tk.Label(outer,text=footer,font=("Aptos",9),fg="#526579",bg="#F4F7FB",wraplength=520,justify="left").pack(fill="x",anchor="w",pady=(0,14))
        btn=tk.Button(outer,text="Rozumiem",font=("Aptos",10,"bold"),bg="#2563EB",fg="white",activebackground="#1D4ED8",activeforeground="white",bd=0,padx=24,pady=8,cursor="hand2",command=win.destroy)
        btn.pack(anchor="e")
        win.update_idletasks()
        # Center relative to the visible PackPilot window, with a screen-center
        # fallback if the main window has not completed its initial layout.
        w,h=win.winfo_reqwidth(),win.winfo_reqheight()
        self.root.update_idletasks()
        rw,rh=self.root.winfo_width(),self.root.winfo_height()
        rx,ry=self.root.winfo_rootx(),self.root.winfo_rooty()
        if rw < 100 or rh < 100:
            sw,sh=win.winfo_screenwidth(),win.winfo_screenheight()
            x,y=(sw-w)//2,(sh-h)//2
        else:
            x=rx+(rw-w)//2; y=ry+(rh-h)//2
        x=max(0,min(x,win.winfo_screenwidth()-w))
        y=max(0,min(y,win.winfo_screenheight()-h))
        win.geometry(f"{w}x{h}+{x}+{y}")
        win.bind("<Return>",lambda e:win.destroy()); win.bind("<Escape>",lambda e:win.destroy())
        btn.focus_set()

    def recalc(self,g):
        total=0; unknown=False; missing_dims=False
        max_l=max_w=sum_h=0.0
        separate_20l=0
        liquid_4_5l=0
        carton_count=0
        for it in g["items"]:
            if it["unit"] is None: unknown=True
            else: total += it["qty"]*it["unit"]
            separate_20l += count_20l_units(it.get("name",""), it.get("qty",1))
            liquid_4_5l += liquid_container_count_4_5l(it.get("name",""), it.get("qty",1))
            carton_count += carton_count_from_name(it.get("name",""), it.get("qty",1))
            grease_pack = grease_400g_pack_count(it.get("name",""), it.get("price"))
            if grease_pack in (12, 24):
                carton_count += (grease_pack // 12) * max(1, int(float(it.get("qty", 1) or 1)))
            if not all(it.get(k) is not None for k in ("length","width","height")):
                missing_dims=True
            else:
                max_l=max(max_l,float(it["length"]))
                max_w=max(max_w,float(it["width"]))
                sum_h += float(it["height"])*float(it["qty"])
        # Shop-wide hard limit: one parcel/list must never exceed 20 kg,
        # regardless of carrier. Extra parcels are only signalled for manual
        # creation; PackPilot does not create or send additional shipments.
        inpost = "inpost" in (g.get("delivery") or "").lower()
        # For 4–5 L liquids there is an additional limit of four containers
        # per parcel. The 20 kg limit applies to every order and carrier.
        liquid_parcels = (liquid_4_5l + 3) // 4 if liquid_4_5l else 0
        weight_parcels = int((total + 19.999999) // 20) if total > 20 else 0
        advisory_parcels = max(separate_20l, liquid_parcels, weight_parcels, 1)
        g["multi_label_count"] = advisory_parcels if (separate_20l > 1 or liquid_parcels > 1 or weight_parcels > 1) else 1
        g["multi_reason"] = (
            f"{liquid_4_5l} kanistrów 4–5 L (maks. 4 na paczkę)" if liquid_parcels > 1 else
            f"waga zamówienia {total:.1f} kg przekracza limit 20 kg" if weight_parcels > 1 else
            "pojemniki 20 L wymagają osobnych listów"
        )
        g["liquid_4_5l_count"] = liquid_4_5l
        g["carton_count"] = carton_count
        # Each 20 L container is a separate parcel/list. The displayed weight is
        # the weight of one such parcel, not the combined weight of all containers.
        if separate_20l:
            total = 20.0
            unknown = False
        elif total > 20:
            # Show only the weight of the first parcel. Never pass a combined
            # order weight above 20 kg to Apilo; remaining weight is signalled
            # through multi_label_count for manual additional parcel creation.
            total = 20.0
            unknown = False
        g["weight"]=total; g["unknown"]=unknown; g["parcel_dims"]=None
        g["dimension_reason"] = ""
        g["estimated_dimension"] = False
        # Explicit shop rule: exactly one 1 L oil bottle as the only order line.
        # This is a special case; do not generalize it to all 1 L products.
        only_item = g.get("items", [None])[0] if len(g.get("items", [])) == 1 else None
        only_name = str((only_item or {}).get("name", "")).lower().replace(",", ".")
        single_1l_oil = bool(
            only_item is not None
            and float(only_item.get("qty", 0) or 0) == 1
            and (
                "olej" in only_name
                or bool(re.search(r"\b\d{1,2}\s*w\s*\d{2}\b", only_name))  # e.g. Shell Helix 5W30
            )
            and not ("black arrow" in only_name or "diesel skydd" in only_name)
            and re.search(r"(?<![0-9])1\s*l\b|(?<![0-9])1000\s*ml\b", only_name)
        )
        if single_1l_oil:
            if inpost:
                g["dimension"] = "A"
                g["dimension_reason"] = "pojedynczy olej 1L jako jedyny produkt = InPost A"
            else:
                g["dimension"] = "30x20x5"
                g["dimension_reason"] = "pojedynczy olej 1L jako jedyny produkt = 30x20x5 cm"
            g["estimated_dimension"] = True
        elif separate_20l:
            g["dimension"] = "C"
            g["dimension_reason"] = "20 L: każdy pojemnik to osobna przesyłka/list"
            g["estimated_dimension"] = True
        elif mixed_order_requires_c(g.get("items", []), liquid_4_5l, carton_count):
            # Conservative warehouse packing: mixed orders containing a 4-5 L
            # canister plus any other product, or an XBrake x12 multipack plus
            # a grease carton, are deliberately upsized to C. This is a whole-
            # order rule and applies to every carrier.
            g["dimension"] = "C" if inpost else "30x30x30"
            g["dimension_reason"] = "zamówienie mieszane z dużym płynem lub dużym zestawem + inne produkty = bezpieczny zapas gabarytu C"
            g["estimated_dimension"] = True
        elif liquid_4_5l >= 5:
            # 5+ canisters means multiple parcels (max four / 20 kg each).
            # Use C consistently for every carrier; create no extra shipment.
            g["dimension"] = "C" if inpost else "30x30x30"
            g["dimension_reason"] = f"płyny 4–5 L: {liquid_4_5l} kanistrów, podział na {liquid_parcels} paczki; gabaryt C"
            g["estimated_dimension"] = True
        elif is_small_glue_order(g.get("items", [])):
            g["dimension"] = "A" if inpost else "30x20x5"
            g["dimension_reason"] = "małe kleje/kleje epoksydowe: 1–5 sztuk = gabaryt A / 30x20x5 cm"
            g["estimated_dimension"] = True
        elif len(g.get("items", [])) == 1 and physical_unit_count(g["items"][0].get("name", ""), g["items"][0].get("qty", 1)) == 1 and is_small_accessory_name(g["items"][0].get("name", "")) and total <= 0.5:
            g["dimension"] = "A" if inpost else "30x20x5"
            g["dimension_reason"] = "pojedynczy drobny produkt/akcesorium = gabaryt A / 30x20x5 cm"
            g["estimated_dimension"] = True
        elif "inpost" in (g.get("delivery") or "").lower() and "minikurier" in (g.get("delivery") or "").lower().replace(" ", ""):
            # Allegro miniKurier24 in the current Apilo form uses radio choices
            # A/B/C (not the old 30x10x5 custom-dimensions widget).
            # Use the same whole-order sizing policy as standard InPost.
            names = [str(it.get("name", "")) for it in g.get("items", [])]
            physical_count = sum(physical_unit_count(it.get("name", ""), it.get("qty", 1)) for it in g.get("items", []))
            has_large_item = False
            towel_count = 0
            for it in g.get("items", []):
                title = str(it.get("name", "")).lower().replace(",", ".")
                normalized = unicodedata.normalize("NFKD", title)
                normalized = "".join(ch for ch in normalized if not unicodedata.combining(ch))
                count = physical_unit_count(title, it.get("qty", 1))
                if "recznik" in normalized:
                    towel_count += count
                if (re.search(r"(?<![0-9])(?:1\s*l|1000\s*ml|[1-9][0-9]*\s*l)\b", title)
                    or re.search(r"(?<![0-9])(?:300|500|600)\s*ml\b", title)
                    or any(token in title for token in ("cx xbrake", "xbrake"))
                    or package_multiplier_from_name(title) > 1):
                    has_large_item = True
            if total >= 8.0:
                g["dimension"] = "C"
                g["dimension_reason"] = "miniKurier24: waga co najmniej 8 kg = gabaryt C"
            elif has_large_item or physical_count > 1 or towel_count > 1:
                g["dimension"] = "B"
                g["dimension_reason"] = "miniKurier24: większy produkt lub kilka produktów = gabaryt B"
            else:
                g["dimension"] = "A"
                g["dimension_reason"] = "miniKurier24: pojedynczy drobny produkt = gabaryt A"
            g["estimated_dimension"] = True
        elif carton_count:
            # Black Arrow Diesel Skydd 1L carton x12 is specifically InPost C,
            # even when there is only one carton. Other carton rules stay unchanged.
            skydd_carton = any(
                "black arrow" in str(it.get("name", "")).lower()
                and "diesel" in str(it.get("name", "")).lower()
                and "skydd" in str(it.get("name", "")).lower()
                and diesel_skydd_carton_total_weight(it.get("name", ""), it.get("qty", 1)) is not None
                for it in g.get("items", [])
            )
            if "inpost" in (g.get("delivery") or "").lower():
                g["dimension"] = "C" if skydd_carton else ("B" if carton_count == 1 else "C")
                g["dimension_reason"] = ("Black Arrow Diesel Skydd karton x12 = InPost C" if skydd_carton else f"kartony zbiorcze: {carton_count}; 1 karton = B, więcej = C")
            else:
                g["dimension"] = "30x20x15" if carton_count == 1 else "30x30x30"
                g["dimension_reason"] = f"kartony zbiorcze: {carton_count}; 1 karton = 30x20x15 (B), więcej = 30x30x30 (C)"
            g["estimated_dimension"] = True
        elif grease_cartridge_count(g.get("items", [])) > 0 and len(g.get("items", [])) == 1:
            # Generic rule for 400 g grease cartridges across brands.
            # Carton quantities are handled above; 1 cartridge = A, 2-11 = B.
            grease_count = grease_cartridge_count(g.get("items", []))
            if "inpost" in (g.get("delivery") or "").lower():
                g["dimension"] = "A" if grease_count == 1 else ("B" if grease_count <= 12 else "C")
                g["dimension_reason"] = f"smar 400 g w kartuszach: {grease_count} szt. = gabaryt {g['dimension']}"
            else:
                g["dimension"] = "30x20x5" if grease_count == 1 else ("30x20x15" if grease_count <= 12 else "30x30x30")
                g["dimension_reason"] = f"smar 400 g w kartuszach: {grease_count} szt. = {g['dimension']}"
            g["estimated_dimension"] = True
        elif "inpost" in (g.get("delivery") or "").lower():
            # Evaluate the whole order, not a single line. Explicit large products
            # and mixed orders require B; one small item/towel may use A.
            names = [str(it.get("name", "")) for it in g.get("items", [])]
            physical_count = sum(physical_unit_count(it.get("name", ""), it.get("qty", 1)) for it in g.get("items", []))
            has_large_item = False
            has_tiny_or_towel = False
            towel_count = 0
            for it in g.get("items", []):
                title = str(it.get("name", "")).lower().replace(",", ".")
                multiplier = physical_unit_count(title, it.get("qty", 1))
                normalized_title = unicodedata.normalize("NFKD", title)
                normalized_title = "".join(ch for ch in normalized_title if not unicodedata.combining(ch))
                if "recznik" in normalized_title:
                    towel_count += multiplier
                if is_tiny_scent_name(title) or is_small_accessory_name(title):
                    has_tiny_or_towel = True
                # 300/500/600 ml CX products and liquids >=1L are at least B.
                if re.search(r"(?<![0-9])(?:1\s*l|1000\s*ml|[1-9][0-9]*\s*l)\b", title) or \
                   re.search(r"(?<![0-9])(?:300|500|600)\s*ml\b", title) or \
                   any(token in title for token in ("cx xbrake", "xbrake")):
                    has_large_item = True
                if package_multiplier_from_name(title) > 1:
                    has_large_item = True
            if total >= 8.0:
                g["dimension"] = "C"
                g["dimension_reason"] = "InPost: łączna waga co najmniej 8 kg = gabaryt C"
            elif has_large_item or physical_count > 1 or towel_count > 1:
                g["dimension"] = "B"
                g["dimension_reason"] = "InPost: większy produkt, zestaw lub kilka produktów = gabaryt B"
            elif total <= 0.5:
                g["dimension"] = "A"
                g["dimension_reason"] = "InPost: pojedynczy drobny produkt = gabaryt A"
            else:
                g["dimension"] = "B"
                g["dimension_reason"] = "InPost: produkt wymaga gabarytu B"
            g["estimated_dimension"] = True
        else:
            # Non-InPost: one small item uses A (30x20x5).
            # Larger orders retain the existing larger parcel presets.
            if is_small_glue_order(g.get("items", [])):
                g["dimension"] = "30x20x5"
                g["dimension_reason"] = "małe kleje/kleje epoksydowe: 1–5 sztuk = 30x20x5 cm"
            elif len(g.get("items", [])) == 1 and physical_unit_count(g["items"][0].get("name", ""), g["items"][0].get("qty", 1)) == 1 and is_small_accessory_name(g["items"][0].get("name", "")) and total <= 0.5:
                g["dimension"] = "30x20x5"
                g["dimension_reason"] = "pojedynczy drobny produkt/akcesorium = gabaryt A (30x20x5)"
            else:
                g["dimension"] = "30x30x30" if total >= 8.0 else "30x20x15"
                g["dimension_reason"] = (
                    "większa paczka: waga/pojemność co najmniej 8 kg/l = gabaryt C (30x30x30)"
                    if total >= 8.0 else
                    "standardowy rozmiar B (30x20x15)"
                )
            g["estimated_dimension"] = True

    def on_tree_click(self,event):
        region=self.tree.identify("region",event.x,event.y)
        col=self.tree.identify_column(event.x)
        iid=self.tree.identify_row(event.y)
        if region=="cell" and col=="#1" and iid and iid in self.orders:
            if iid in self.checked_orders:
                self.checked_orders.remove(iid)
            else:
                self.checked_orders.add(iid)
            self.select_all_var.set(bool(self.orders) and len(self.checked_orders)==len(self.orders))
            self.refresh()
            return "break"

    def carrier_matches(self, delivery, selected=None):
        selected = self.selected_carriers
        if "Wszystkie" in selected:
            return True
        if not selected:
            return False
        d = (delivery or "").lower()
        checks = {
            "InPost": "inpost" in d,
            "Orlen": "orlen" in d,
            "DPD": "dpd" in d,
            "DHL": "dhl" in d,
            "One Allegro": "one" in d or "allegro one" in d,
            "Pocztex": "pocztex" in d,
        }
        return any(checks.get(name, False) for name in selected)

    def on_carrier_filter(self, changed):
        # "Wszystkie" is an exclusive mode. Individual carriers are multi-select.
        if changed == "Wszystkie":
            if self.carrier_vars["Wszystkie"].get():
                self.selected_carriers = {"Wszystkie"}
            else:
                self.selected_carriers = set()
        else:
            # Selecting or deselecting any individual carrier exits "Wszystkie".
            self.selected_carriers.discard("Wszystkie")
            if self.carrier_vars[changed].get():
                self.selected_carriers.add(changed)
            else:
                self.selected_carriers.discard(changed)

        # Synchronize EVERY checkbox from the authoritative selection set.
        # This prevents stale checked states when switching back to "Wszystkie".
        for name, var in self.carrier_vars.items():
            var.set(name in self.selected_carriers)

        self.refresh()
        if "Wszystkie" in self.selected_carriers:
            label="Wszystkie"
        elif self.selected_carriers:
            label=", ".join(x for x in ("InPost","Orlen","DPD","DHL","One Allegro","Pocztex") if x in self.selected_carriers)
        else:
            label="brak przewoźników"
        self.status.set(f"Filtr: {label} • wyświetlono {len(self.visible_order_ids())} z {len(self.orders)} zamówień.")

    def visible_order_ids(self):
        return [oid for oid, order in self.orders.items()
                if self.carrier_matches(order.get("delivery", ""))]

    # Legacy single-choice combobox handler removed. The carrier controls above
    # use on_carrier_filter(changed) and must remain the sole handler for them.

    def toggle_all(self):
        visible=set(self.visible_order_ids())
        if self.select_all_var.get():
            self.checked_orders.update(visible)
        else:
            self.checked_orders.difference_update(visible)
        self.refresh()

    def delete_checked(self):
        targets=[oid for oid in self.checked_orders if oid in self.orders]
        if not targets:
            messagebox.showinfo("Brak zaznaczeń","Zaznacz checkboxem zamówienia, które chcesz usunąć.")
            return
        answer=messagebox.askyesno("Potwierdź usuwanie",f"Czy na pewno usunąć {len(targets)} zaznaczonych zamówień z bieżącej listy?\n\nBaza produktów i zapamiętane reguły uczenia nie zostaną usunięte.")
        if not answer:return
        for oid in targets:
            order=self.orders.get(oid)
            if order is not None:
                record_id=processing_record_id(oid,order_signature(order))
                c=db(); c.execute("DELETE FROM order_processing WHERE record_id=? AND state='error'",(record_id,)); c.commit(); c.close()
            self.orders.pop(oid,None)
            self.order_fill_status.pop(oid,None)
            self.order_errors.pop(oid,None)
        self.checked_orders.clear()
        self.select_all_var.set(False)
        self.refresh()
        self.status.set(f"Usunięto {len(targets)} zamówień z bieżącej listy.")

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        self.completed_tree.delete(*self.completed_tree.get_children())
        self.checked_orders.intersection_update(self.orders.keys())
        visible_ids=self.visible_order_ids()
        self.select_all_var.set(bool(visible_ids) and all(oid in self.checked_orders for oid in visible_ids))
        # One order remains one Treeview row; render each product on its own
        # visual line inside the products cell. Treeview has a shared rowheight,
        # so size it to the largest visible order to avoid clipping multiline text.
        max_product_lines = max(
            [len(self.orders[oid].get("items", [])) for oid in visible_ids]
            + [len(entry.get("order", {}).get("items", [])) for entry in self.completed_orders.values()]
            + [1]
        )
        products_row_height = max(42, min(220, 18 * max_product_lines + 16))
        self.tree_style.configure("Orders.Treeview", rowheight=products_row_height, font=("Aptos", 10))
        self.tree_style.configure("Completed.Treeview", rowheight=products_row_height, font=("Aptos", 10))
        for oid in visible_ids:
            g=self.orders[oid]
            if g.get("multi_label_count",0) > 1:
                status=f'{g["multi_label_count"]} PACZKI — DODATKOWE RĘCZNIE'
            else:
                status="BRAK WAGI" if g["unknown"] else ("BŁĄD — PONÓW" if self.order_fill_status.get(oid)=="error" else ("Z HISTORII" if g.get("learned") else ("SZACUNEK — SPRAWDŹ" if g.get("estimated_dimension") else "Do sprawdzenia")))
            mark="☑" if oid in self.checked_orders else "☐"
            fill_state=self.order_fill_status.get(oid)
            row_tags=("fill_error",) if fill_state=="error" else (("checked_order",) if oid in self.checked_orders else ())
            product_lines = [f'{item["name"]} × {item["qty"]:g}' for item in g.get("items", [])]
            products_text = "\n".join(product_lines) if product_lines else "—"
            self.tree.insert("", "end", iid=oid, tags=row_tags,
                values=(mark, oid, g["delivery"], products_text,
                        f'{g["weight"]:.3f}', g["dimension"], status))
        for record_id, entry in self.completed_orders.items():
            oid=entry["id"]; g=entry["order"]
            product_lines = [f'{item.get("name", "")} × {float(item.get("qty", 0) or 0):g}'
                             for item in g.get("items", [])]
            products_text = "\n".join(product_lines) if product_lines else "—"
            self.completed_tree.insert("", "end", iid=record_id, tags=("fill_success",),
                values=("", oid, g.get("delivery", ""), products_text,
                        f'{float(g.get("weight", 0) or 0):.3f}', g.get("dimension", ""),
                        "UZUPEŁNIONO • " + str(entry.get("updated_at") or "")))

    def selected_id(self):
        sel=self.tree.selection()
        if not sel:
            return None
        iid=sel[0]
        if iid in self.orders:
            return iid
        parent=self.tree.parent(iid)
        return parent if parent in self.orders else None

    def edit_selected(self):
        oid=self.selected_id()
        if not oid: messagebox.showinfo("Wybierz zamówienie","Zaznacz zamówienie w tabeli."); return
        g=self.orders[oid]
        win=tk.Toplevel(self.root); win.title("Ręczna edycja zamówienia "+oid); win.geometry("470x350"); win.transient(self.root); win.grab_set()
        ttk.Label(win,text=oid,font=("Aptos",13,"bold")).pack(anchor="w",padx=14,pady=(14,8))
        if g.get("multi_label_count",0) > 1:
            limit_note = ("Dla płynów 4–5 L: maksymalnie 4 pojemniki i 20 kg na paczkę. "
                          if g.get("liquid_4_5l_count", 0) else
                          ("Waga jednej paczki InPost: maksymalnie 20 kg. " if "inpost" in g["delivery"].lower() else "Sprawdź limit przewoźnika. "))
            ttk.Label(win,text=f'UWAGA: potrzebne około {g["multi_label_count"]} paczki. {g.get("multi_reason", "Przekroczony limit jednej paczki.")} {limit_note}Dodatkową przesyłkę utwórz ręcznie.',foreground="#9a4b00",wraplength=430).pack(anchor="w",padx=14,pady=4)
        ttk.Label(win,text="Łączna waga przesyłki (kg) — możesz poprawić ręcznie:").pack(anchor="w",padx=14)
        wvar=tk.StringVar(value=f'{g["weight"]:.3f}')
        ttk.Entry(win,textvariable=wvar,width=22).pack(anchor="w",padx=14,pady=5)
        ttk.Label(win,text="Gabaryt / wymiary:").pack(anchor="w",padx=14,pady=(10,2))
        dvar=tk.StringVar(value=g["dimension"])
        opts=(["A","B","C","30x10x5"] if "minikurier" in g["delivery"].lower().replace(" ", "") else ["A","B","C"]) if "inpost" in g["delivery"].lower() else ["30x20x5","30x20x15","30x30x30","Własne"]
        cb=ttk.Combobox(win,textvariable=dvar,values=opts,width=20)
        cb.pack(anchor="w",padx=14)
        dims=g.get("parcel_dims")
        dims_text=("Szacowane wymiary paczki: "+ " × ".join(f"{x:.1f}" for x in dims)+" cm") if dims else "Brak wymiarów produktów — uzupełnij je w edycji pozycji."
        ttk.Label(win,text=dims_text,wraplength=420).pack(anchor="w",padx=14,pady=8)
        note = g.get("dimension_reason") or "Automatyczny dobór na podstawie wymiarów zapisanych produktów."
        ttk.Label(win,text=note,wraplength=420).pack(anchor="w",padx=14)
        def save():
            try:
                val=float(wvar.get().replace(",","."))
                if val<=0: raise ValueError()
            except: messagebox.showerror("Błędna waga","Wpisz dodatnią wagę w kg."); return
            chosen=dvar.get().strip() or "DO USTALENIA"
            if "inpost" in g["delivery"].lower() and chosen not in (("A","B","C","30x10x5") if "minikurier" in g["delivery"].lower().replace(" ", "") else ("A","B","C")):
                messagebox.showerror("Nieprawidłowy gabaryt","Dla InPost można wybrać wyłącznie A, B lub C."); return
            g["weight"]=val; g["dimension"]=chosen
            g["manual_weight"]=True; g["learned"]=False
            remember_decision(g,oid)
            self.refresh(); win.destroy()
            messagebox.showinfo("Zapisano przykład","Program zapamiętał gabaryt dla tej kombinacji produktów i przewoźnika. Przy kolejnym identycznym zamówieniu zaproponuje ten wybór.")
        ttk.Button(win,text="Zapisz zmiany",command=save).pack(pady=15)

    def show_items(self):
        oid=self.selected_id()
        if not oid: messagebox.showinfo("Wybierz zamówienie","Zaznacz zamówienie."); return
        g=self.orders[oid]
        win=tk.Toplevel(self.root); win.title("Produkty w zamówieniu "+oid); win.geometry("900x430")
        cols=("name","sku","qty","unit","length","width","height","line","source")
        tree=ttk.Treeview(win,columns=cols,show="headings",height=11)
        for c,l,w in [("name","Produkt",260),("sku","SKU",120),("qty","Ilość",55),("unit","Waga kg",75),("length","Dł. cm",65),("width","Szer. cm",65),("height","Wys. cm",65),("line","Waga pozycji",90),("source","Źródło",120)]:
            tree.heading(c,text=l); tree.column(c,width=w)
        tree.pack(fill="both",expand=True,padx=10,pady=10)
        for i,it in enumerate(g["items"]):
            tree.insert("","end",iid=str(i),values=(it["name"],it["sku"],it["qty"],"" if it["unit"] is None else it["unit"],it.get("length") or "",it.get("width") or "",it.get("height") or "","" if it["unit"] is None else round(it["unit"]*it["qty"],3),it["source"]))
        def edit_item():
            sel=tree.selection()
            if not sel:return
            it=g["items"][int(sel[0])]
            dlg=tk.Toplevel(win); dlg.title("Popraw produkt"); dlg.geometry("420x230")
            ttk.Label(dlg,text=it["name"],wraplength=380).pack(padx=12,pady=12)
            q=tk.StringVar(value=str(it["qty"])); u=tk.StringVar(value="" if it["unit"] is None else str(it["unit"]))
            lv=tk.StringVar(value="" if it.get("length") is None else str(it["length"]))
            wv=tk.StringVar(value="" if it.get("width") is None else str(it["width"]))
            hv=tk.StringVar(value="" if it.get("height") is None else str(it["height"]))
            for label,var in [("Ilość:",q),("Waga jednej sztuki (kg):",u),("Długość (cm):",lv),("Szerokość (cm):",wv),("Wysokość (cm):",hv)]:
                ttk.Label(dlg,text=label).pack(); ttk.Entry(dlg,textvariable=var).pack()
            def save_item():
                try:
                    qty=float(q.get().replace(",", ".")); unit=float(u.get().replace(",", "."))
                    length=float(lv.get().replace(",", ".")); width=float(wv.get().replace(",", ".")); height=float(hv.get().replace(",", "."))
                    if min(qty,unit,length,width,height)<=0: raise ValueError()
                except: messagebox.showerror("Błędne dane","Podaj dodatnie wartości ilości, wagi i trzech wymiarów."); return
                it["qty"]=qty; it["unit"]=unit; it["length"]=length; it["width"]=width; it["height"]=height; it["source"]="ręcznie poprawiono wagę i wymiary"
                c=db()
                c.execute("UPDATE products SET sku=?, ean=?, name=?, unit_weight=?, length_cm=?, width_cm=?, height_cm=? WHERE product_key=?",
                    (it["sku"],it["ean"],it["name"],unit,length,width,height,it["key"]))
                if c.rowcount == 0:
                    c.execute("INSERT INTO products(product_key,sku,ean,name,unit_weight,length_cm,width_cm,height_cm) VALUES(?,?,?,?,?,?,?,?)",
                        (it["key"],it["sku"],it["ean"],it["name"],unit,length,width,height))
                c.commit(); c.close()
                self.recalc(g); dlg.destroy(); win.destroy(); self.refresh(); self.show_items()
            ttk.Button(dlg,text="Zapisz wagę i wymiary produktu",command=save_item).pack(pady=12)
        ttk.Button(win,text="Edytuj zaznaczoną pozycję",command=edit_item).pack(pady=(0,12))

    def prepare_existing_chrome(self):
        """Restart Chrome with CDP using a copy of the user's existing profile."""
        if sys.platform not in ("win32", "darwin", "linux"):
            messagebox.showerror("Chrome", "Ta platforma nie jest obsługiwana.")
            return False

        answer = messagebox.askyesno(
            "Przygotować Chrome?",
            "Aby PackPilot mógł uzupełniać wagę i gabaryt, Chrome musi zostać uruchomiony "
            "z lokalnym portem sterowania. Program skopiuje profil Chrome do folderu "
            "ApiloAutomat (oryginalny profil pozostanie nietknięty), a następnie uruchomi "
            "Chrome z kopią profilu. Zalogowanie do Apilo może zostać zachowane.\n\n"
            "Zapisz wcześniej pracę w otwartych kartach. Czy kontynuować?"
        )
        if not answer:
            return False

        source = chrome_profile_paths()
        target = APP_DIR / "ChromeProfilSterowany"
        chrome = next((x for x in chrome_executable_candidates() if x.exists()), None)
        if not chrome or not source.exists():
            messagebox.showerror(
                "Nie znaleziono Chrome",
                "Nie udało się znaleźć Google Chrome lub jego profilu użytkownika. "
                "Zainstaluj Chrome i uruchom go przynajmniej raz."
            )
            return False

        try:
            self.status.set("Zamykanie Chrome i przygotowanie kopii profilu...")
            self.root.update_idletasks()
            if sys.platform == "darwin":
                subprocess.run(
                    ["osascript", "-e", 'tell application "Google Chrome" to quit'],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15
                )
            elif os.name == "nt":
                subprocess.run(
                    ["taskkill", "/IM", "chrome.exe", "/F"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
            else:
                subprocess.run(
                    ["pkill", "-x", "chrome"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
            time.sleep(2)

            if not target.exists():
                self.status.set("Kopiowanie profilu Chrome — może potrwać kilka minut...")
                self.root.update_idletasks()
                ignore = shutil.ignore_patterns(
                    "Cache", "Code Cache", "GPUCache", "ShaderCache",
                    "GrShaderCache", "Crashpad", "BrowserMetrics",
                    "SingletonLock", "SingletonCookie", "SingletonSocket",
                    "*.tmp", "*.log"
                )
                shutil.copytree(source, target, ignore=ignore)

            subprocess.Popen([
                str(chrome), "--remote-debugging-port=9222",
                f"--user-data-dir={target}", "--profile-directory=Default",
                "--no-first-run", "--new-window",
                "https://marex.apilo.com/warehouse/shipment"
            ])
            self.status.set("Uruchomiono Chrome z kopią profilu. Otwórz Apilo i kliknij „Generuj”.")
            messagebox.showinfo(
                "Chrome uruchomiony",
                "Chrome został uruchomiony z kopią dotychczasowego profilu.\n"
                "Sprawdź, czy Apilo jest zalogowane. Jeśli poprosi o logowanie, zaloguj się "
                "w tym oknie. Następnie kliknij „Generuj”.\n\n"
                "PackPilot nie tworzy etykiet ani nie nadaje przesyłek."
            )
            return True
        except Exception as e:
            messagebox.showerror("Nie udało się przygotować Chrome", str(e))
            return False

    def show_generation_progress(self, count):
        """Show a modern, non-blocking progress window while Apilo is being filled."""
        self.close_generation_progress()
        win = tk.Toplevel(self.root)
        self.progress_window = win
        self.progress_started_at = time.time()
        self.progress_count = int(count)
        win.title("PackPilot • Generowanie")
        win.configure(bg="#202127")
        win.resizable(False, False)
        win.transient(self.root)
        win.protocol("WM_DELETE_WINDOW", lambda: None)
        try:
            # Keep Chrome/Apilo focused so its content script continues processing.
            # The progress window remains visible without explicitly stealing focus.
            win.attributes("-topmost", True)
        except Exception:
            pass
        width, height = 470, 250
        self.root.update_idletasks()
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width()-width)//2)
        y = self.root.winfo_rooty() + max(0, (self.root.winfo_height()-height)//2)
        win.geometry(f"{width}x{height}+{x}+{y}")

        card = tk.Frame(win, bg="#2B2D31", highlightthickness=1, highlightbackground="#41434B")
        card.pack(fill="both", expand=True, padx=12, pady=12)
        tk.Label(card, text="PACKPILOT", bg="#2B2D31", fg="#F2F3F5",
                 font=("Aptos", 17, "bold")).pack(anchor="w", padx=24, pady=(20, 2))
        tk.Label(card, text="Trwa uzupełnianie danych w Apilo", bg="#2B2D31", fg="#B5BAC1",
                 font=("Aptos", 10)).pack(anchor="w", padx=24)
        self.progress_message = tk.Label(card, text=f"Przygotowano {count} zamówień do obsłużenia…",
                 bg="#2B2D31", fg="#FFFFFF", font=("Aptos", 10, "bold"))
        self.progress_message.pack(anchor="w", padx=24, pady=(22, 8))
        style = ttk.Style(win)
        style.configure("PackPilot.Horizontal.TProgressbar", troughcolor="#202127",
                        background="#19C6B4", bordercolor="#202127", lightcolor="#35DCCB",
                        darkcolor="#109F93", thickness=10)
        self.progress_bar = ttk.Progressbar(card, mode="indeterminate", length=410,
                                             style="PackPilot.Horizontal.TProgressbar")
        self.progress_bar.pack(fill="x", padx=24, pady=(0, 10))
        self.progress_bar.start(12)
        self.progress_time = tk.Label(card, text="Czas: 00:00", bg="#2B2D31", fg="#9BA1AA",
                                      font=("Aptos", 9))
        self.progress_time.pack(anchor="w", padx=24)
        tk.Label(card, text="Nie zamykaj karty Apilo podczas pracy programu.",
                 bg="#2B2D31", fg="#777E89", font=("Aptos", 8)).pack(anchor="w", padx=24, pady=(8, 0))
        win.update_idletasks()
        self.update_generation_progress()

    def update_generation_progress(self):
        win = self.progress_window
        if not win or not win.winfo_exists() or self.progress_started_at is None:
            return
        elapsed = max(0, int(time.time() - self.progress_started_at))
        mins, secs = divmod(elapsed, 60)
        try:
            self.progress_time.configure(text=f"Czas: {mins:02d}:{secs:02d}")
        except Exception:
            return
        self.progress_after_id = self.root.after(500, self.update_generation_progress)

    def finish_generation_progress(self, message):
        win = self.progress_window
        if not win or not win.winfo_exists():
            return
        try:
            if self.progress_after_id:
                self.root.after_cancel(self.progress_after_id)
                self.progress_after_id = None
            self.progress_bar.stop()
            self.progress_message.configure(text=message, fg="#57F287")
            self.progress_time.configure(text="Zakończono")
            self.root.after(1800, self.close_generation_progress)
        except Exception:
            self.close_generation_progress()

    def close_generation_progress(self):
        if self.progress_after_id:
            try: self.root.after_cancel(self.progress_after_id)
            except Exception: pass
            self.progress_after_id = None
        win = self.progress_window
        self.progress_window = None
        self.progress_started_at = None
        if win:
            try:
                if hasattr(self, "progress_bar"): self.progress_bar.stop()
                win.destroy()
            except Exception: pass

    def fill_apilo(self):
        if not self.orders:
            messagebox.showinfo("Brak zamówień", "Najpierw wczytaj plik z zamówieniami.")
            return
        if not self.bridge_server:
            messagebox.showerror("Brak połączenia", "Nie działa lokalny most do rozszerzenia Chrome. Zamknij inne kopie programu i uruchom ponownie.")
            return
        payload = []
        for oid in self.visible_order_ids():
            order = self.orders[oid]
            if order.get("unknown") or not order.get("weight") or order.get("weight") <= 0:
                continue
            carrier_name = str(order.get("delivery", "") or "")
            payload_weight = float(order["weight"])
            # Final safety guard for every carrier: never send more than 20 kg
            # as the weight of one parcel. Additional parcels are indicated
            # separately and must be created manually by the operator.
            payload_weight = min(payload_weight, 20.0)
            payload.append({
                "id": oid,
                "weight": round(payload_weight, 3),
                "dimension": order.get("dimension", "B"),
                "carrier": carrier_name
            })
            self.inflight_signatures[oid]=order_signature(order)
        if not payload:
            messagebox.showwarning("Brak danych", "Nie ma zamówień z wyliczoną wagą do uzupełnienia.")
            return
        # Clear stale commands and queue exactly one fill request.
        while True:
            try: BRIDGE_QUEUE.get_nowait()
            except queue.Empty: break
        self.show_generation_progress(len(payload))
        BRIDGE_QUEUE.put({"action":"fill_orders","orders":payload})
        self.status.set("PackPilot rozpoczął uzupełnianie danych w Apilo.")
        frame_note = "Nie otrzymano jeszcze sygnału z rozszerzenia Chrome."
        if self.last_frame_status:
            st = self.last_frame_status.get("status", {})
            frame_note = (
                "Ostatni sygnał rozszerzenia: formularz " +
                ("WYKRYTY" if st.get("hasForm") else "NIEWYKRYTY") +
                ", liczba pól wagi: " + str(st.get("fieldCount", 0)) +
                ", ramka: " + ("główna" if st.get("isTop") else "podrzędna") + "."
            )
        # No blocking popup: progress and browser guidance stay in the status bar.
        self.status.set("Wysłano dane do Apilo. " + frame_note + " Program nie nadaje przesyłek ani nie tworzy etykiet.")

    def show_frame_status(self, payload):
        status = payload.get("status", {})
        if status.get("bridgeOffline"):
            self.status.set("Rozszerzenie działa, ale nie może połączyć się z lokalnym programem.")
        elif status.get("pollError"):
            self.status.set("Błąd komunikacji rozszerzenia: " + str(status.get("pollError"))[:120])
        elif status.get("hasForm"):
            self.status.set("Chrome widzi formularz Apilo: wykryto " + str(status.get("fieldCount", 0)) + " pól wagi. Można użyć „Generuj”.")
        else:
            self.status.set("Rozszerzenie zgłasza ramkę Chrome, ale nie widzi pól formularza. Otwórz „Wyślij przesyłki”.")

    def bridge_result(self, result):
        filled = result.get("filled", 0)
        missing = result.get("missing", [])
        failed = result.get("failed", [])
        completed = set(str(x) for x in result.get("completed", []))
        failed_ids = set(str(x) for x in result.get("failed_ids", []))
        missing_ids = set(str(x) for x in result.get("missing_ids", []))
        for item in list(failed):
            match=re.match(r"^([^: (]+)", str(item))
            if match: failed_ids.add(match.group(1))
        for item in list(missing):
            match=re.match(r"^([^: (]+)", str(item))
            if match: missing_ids.add(match.group(1))
        # Orders absent from the currently open Apilo tab are not errors:
        # leave them on the main list, without red status or archival.
        # Only genuine write/verification failures are marked red.
        # A mixed/ambiguous result must never archive an order as successful.
        completed.difference_update(failed_ids)
        moved=0
        for oid in completed:
            if oid not in self.orders: continue
            order=self.orders[oid]
            detail="Dane przesyłki wpisane i zweryfikowane w formularzu Apilo."
            record_id=save_order_processing(oid,order,"success",detail)
            self.completed_orders[record_id]={"id":oid,"order":order,"message":detail,"updated_at":time.strftime("%Y-%m-%d %H:%M:%S")}
            self.orders.pop(oid,None)
            self.order_fill_status.pop(oid,None)
            self.order_errors.pop(oid,None)
            self.inflight_signatures.pop(oid,None)
            self.checked_orders.discard(oid)
            moved+=1
        for oid in missing_ids:
            self.inflight_signatures.pop(oid, None)
        for oid in failed_ids:
            if oid not in self.orders: continue
            order=self.orders[oid]
            reason=next((str(x) for x in list(failed)+list(missing) if str(x).startswith(oid)), "Nie udało się potwierdzić poprawnego uzupełnienia.")
            save_order_processing(oid,order,"error",reason)
            self.order_fill_status[oid]="error"
            self.order_errors[oid]=reason
            self.inflight_signatures.pop(oid,None)
        self.refresh()
        if failed or missing:
            self.finish_generation_progress(f"Zakończono: {moved} wykonanych, {len(failed)} błędów")
        else:
            self.finish_generation_progress(f"Gotowe! Uzupełniono {moved} zamówień")
        msg = f"Poprawnie uzupełniono: {moved}. Błędy: {len(failed)}. Pominięto (nie ma na aktualnej liście Apilo): {len(missing)}."
        self.status.set(msg)
        details=[]
        if missing: details.append("Pominięto zamówienia nieobecne na aktualnej liście Apilo: "+", ".join(missing[:15]))
        if failed: details.append("Problemy: "+"; ".join(failed[:15]))
        # Results are reflected directly in the order list and the status bar.
        # Successfully written orders are moved to "Wykonane" without a modal.
        if failed or missing:
            self.status.set(msg + " Szczegóły błędów są widoczne w statusie zamówień.")
        else:
            self.status.set(msg + " Zamówienia przeniesiono do zakładki Wykonane.")

    def find_apilo(self):
        """Find the Apilo tab through Chrome DevTools on macOS/Linux, or windows on Windows."""
        if sys.platform in ("darwin", "linux"):
            try:
                with urllib.request.urlopen("http://127.0.0.1:9222/json", timeout=2) as response:
                    tabs = json.loads(response.read().decode("utf-8"))
                matches = [
                    tab for tab in tabs
                    if tab.get("type") == "page"
                    and "apilo" in (tab.get("url", "") + " " + tab.get("title", "")).lower()
                ]
                if matches:
                    self.chrome_match = matches[0]
                    self.status.set("Znaleziono kartę Apilo w Chrome: " + self.chrome_match.get("title", "Apilo"))
                    messagebox.showinfo("Znaleziono Apilo", "Znaleziono kartę Apilo w Chrome. Możesz ją aktywować.")
                else:
                    self.chrome_match = None
                    messagebox.showwarning(
                        "Nie znaleziono karty Apilo",
                        "Chrome działa z portem sterowania, ale nie znaleziono karty Apilo. "
                        "Otwórz Apilo w przygotowanym oknie Chrome i spróbuj ponownie."
                    )
            except Exception:
                self.chrome_match = None
                messagebox.showwarning(
                    "Chrome nie jest przygotowany",
                    "Nie można połączyć się z Chrome przez port 9222. "
                    "Najpierw wybierz przygotowanie Chrome w PackPilot."
                )
            return

        try:
            import pygetwindow as gw
            wins = gw.getAllWindows()
            chrome = [w for w in wins if w.title and "chrome" in w.title.lower()]
            matches = [w for w in chrome if "apilo" in w.title.lower()]
            if matches:
                self.chrome_match = matches[0]
                self.status.set("Znaleziono okno Apilo w Chrome: " + self.chrome_match.title)
                messagebox.showinfo("Znaleziono Apilo", "Znaleziono okno Chrome z Apilo. Możesz kliknąć „Aktywuj znalezione okno”.")
            elif chrome:
                titles = "\n".join(w.title for w in chrome[:8])
                self.chrome_match = None
                messagebox.showwarning("Nie znaleziono karty Apilo", "Znaleziono Chrome, ale tytuł żadnego okna nie zawiera 'Apilo'. Otwórz Apilo w Chrome i spróbuj ponownie.\n\nOkna Chrome:\n" + titles)
            else:
                messagebox.showwarning("Brak Chrome", "Nie znaleziono otwartego okna Google Chrome.")
        except Exception as e:
            messagebox.showerror("Błąd wykrywania", str(e))

    def focus_apilo(self):
        if not self.chrome_match:
            messagebox.showinfo("Najpierw wyszukaj", "Najpierw kliknij „Szukaj okna Apilo w Chrome”.")
            return
        try:
            if sys.platform == "darwin":
                target_url = self.chrome_match.get("url", "")
                # Activate Chrome and select the already-open Apilo tab by URL.
                script = 'tell application "Google Chrome" to activate'
                subprocess.run(["osascript", "-e", script], check=False,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if target_url:
                    safe_url = target_url.replace("\\\\", "\\\\\\\\").replace('"', '\\\\"')
                    script = (
                        'tell application "Google Chrome" to repeat with w in windows\n'
                        'repeat with t in tabs of w\n'
                        f'if URL of t is "{safe_url}" then set active tab index of w to (index of t)\n'
                        'end repeat\nend repeat'
                    )
                    subprocess.run(["osascript", "-e", script], check=False,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.status.set("Aktywowano kartę Apilo w Chrome.")
            elif sys.platform == "linux":
                subprocess.run(["wmctrl", "-a", "Google Chrome"], check=False)
                self.status.set("Przełączono na Google Chrome.")
            else:
                self.chrome_match.restore()
                self.chrome_match.activate()
                self.status.set("Aktywowano okno: " + self.chrome_match.title)
        except Exception as e:
            messagebox.showerror("Nie udało się aktywować okna", str(e))

    def export(self):
        if not self.orders: messagebox.showinfo("Brak danych","Najpierw wczytaj zamówienia."); return
        p=filedialog.asksaveasfilename(defaultextension=".csv",initialfile="apilo_wagi_gabaryty.csv",filetypes=[("CSV","*.csv")])
        if not p:return
        with open(p,"w",newline="",encoding="utf-8-sig") as f:
            w=csv.writer(f,delimiter=";")
            w.writerow(["Nr zamówienia","Dostawa","Łączna waga kg","Gabaryt","Status uczenia"])
            for oid,g in self.orders.items():
                w.writerow([oid,g["delivery"],str(round(g["weight"],3)).replace(".",","),g["dimension"],"Z HISTORII" if g.get("learned") else ("BRAK WAGI" if g["unknown"] else "DO WERYFIKACJI")])
        messagebox.showinfo("Eksport","Zapisano podsumowanie.")

if __name__=="__main__":
    root=tb.Window(themename="darkly"); App(root); root.mainloop()
