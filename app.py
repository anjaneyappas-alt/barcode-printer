"""Label Print: search a Zoho Inventory PO / PR number, SKU or item name,
check the QR label preview, and print labels (3.98 x 1 in, two across) from a new tab."""
import json
import os
import re
import sys
import time
import types
from concurrent.futures import ThreadPoolExecutor

import requests
import streamlit as st
import streamlit.components.v1 as components

st.set_page_config(page_title="Label Print", page_icon="🏷️", layout="wide")

st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Source+Sans+3:wght@400;600;700;800&display=swap');
[data-testid="stAppViewContainer"] { background: #EEF2F6; }
[data-testid="stHeader"] { display: none; }              /* stops Streamlit's top bar covering the search row */
[data-testid="stToolbar"], #MainMenu, footer { visibility: hidden; }
.block-container { padding-top: 2rem; max-width: 1240px; }
html, body, [data-testid="stAppViewContainer"], input, button {
  font-family: "Source Sans 3", system-ui, -apple-system, "Segoe UI", sans-serif; }
.lp-title { font-size: 2.1rem; font-weight: 800; color: #0F172A; margin: 18px 0 2px; letter-spacing: -.01em; }
.lp-sub { color: #475569; margin: 0 0 14px; }
[data-testid="stTextInput"] input { min-height: 48px; font-size: 1.02rem; background: #fff; border-radius: 10px;
  padding-left: 40px; background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='18' height='18' fill='none' stroke='%2364748B' stroke-width='2' stroke-linecap='round' viewBox='0 0 24 24'%3E%3Ccircle cx='11' cy='11' r='8'/%3E%3Cpath d='m21 21-4.3-4.3'/%3E%3C/svg%3E");
  background-repeat: no-repeat; background-position: 14px center; }
[data-testid="stTextInput"] > div, [data-testid="stTextInput"] > div > div { border-radius: 10px; border-color: #CBD5E1; }
[data-testid="stFormSubmitButton"] button, [data-testid="stButton"] button {
  min-height: 48px; border-radius: 10px; font-weight: 600; background: #fff; border: 1px solid #CBD5E1; color: #0F172A; }
[data-testid="stFormSubmitButton"] button:hover { border-color: #94A3B8; color: #0F172A; }
[data-testid="stFormSubmitButton"] button[kind="primaryFormSubmit"] { background: #0F172A; border-color: #0F172A; color: #fff; }
[data-testid="stFormSubmitButton"] button[kind="primaryFormSubmit"]:hover { background: #1E293B; border-color: #1E293B; color: #fff; }
[data-testid="stForm"] { border: 0; padding: 0; }
.lp-hint { color: #64748B; font-size: .85rem; margin: -4px 0 8px; }
</style>
""", unsafe_allow_html=True)

# ---------------- settings ----------------
def secret(name, default=""):
    try:
        v = st.secrets.get(name)
    except Exception:
        v = None
    return str(v if v not in (None, "") else os.environ.get(name, default)).strip()


DC = secret("ZOHO_DC", "in")
ACCOUNTS = secret("ZOHO_ACCOUNTS_BASE") or f"https://accounts.zoho.{DC}"
API = secret("ZOHO_API_BASE") or f"https://www.zohoapis.{DC}/inventory/v1"
ORG = secret("ZOHO_ORG_ID", "60075214606")
CLIENT_ID = secret("ZOHO_CLIENT_ID")
CLIENT_SECRET = secret("ZOHO_CLIENT_SECRET")
REFRESH_TOKEN = secret("ZOHO_REFRESH_TOKEN")
APP_PASSWORD = secret("APP_PASSWORD")

TWO_WORD = {"asian paints", "myk laticrete", "anchor panasonic", "dr. fixit", "dr fixit",
            "action tesa", "adani acc", "cp plus", "ao smith", "jon bhandari",
            "diversey taski", "birla opus"}


class ZohoError(Exception):
    pass


# ---------------- Zoho ----------------
# Kept across reruns and users (Streamlit re-runs this file, but sys.modules persists).
_STORE = sys.modules.setdefault("_label_print_store", types.ModuleType("_label_print_store"))
if not hasattr(_STORE, "token"):
    _STORE.token = {"token": None, "exp": 0.0}
    _STORE.items = {}


def get_token(force=False):
    box = _STORE.token
    if not force and box["token"] and time.time() < box["exp"] - 60:
        return box["token"]
    r = requests.post(f"{ACCOUNTS}/oauth/v2/token", params={
        "refresh_token": REFRESH_TOKEN, "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET, "grant_type": "refresh_token"}, timeout=20)
    body = r.json() if r.content else {}
    if "access_token" not in body:
        raise ZohoError(f"Zoho login failed ({body.get('error', r.status_code)}). "
                        "Check ZOHO_CLIENT_ID, ZOHO_CLIENT_SECRET and ZOHO_REFRESH_TOKEN in Secrets.")
    box["token"] = body["access_token"]
    box["exp"] = time.time() + int(body.get("expires_in", 3600))
    return box["token"]


def zget(path, **params):
    for attempt in (1, 2):
        r = requests.get(f"{API}{path}", params={"organization_id": ORG, **params},
                         headers={"Authorization": f"Zoho-oauthtoken {get_token(force=attempt == 2)}"},
                         timeout=30)
        if r.status_code == 401 and attempt == 1:
            continue
        break
    if r.status_code == 429:
        raise ZohoError("Zoho is rate-limiting requests. Wait a minute and try again.")
    try:
        body = r.json()
    except ValueError:
        body = {}
    if not r.ok or body.get("code", 0) != 0:
        raise ZohoError(f"Zoho error on {path}: {body.get('message', r.status_code)}")
    return body


def pick(d, *keys):
    for k in keys:
        v = (d or {}).get(k)
        if v not in (None, ""):
            return v
    return ""


def get_item(item_id, cache):
    hit = cache.get(item_id)
    if hit and time.time() - hit[0] < 12 * 3600:
        return hit[1]
    it = zget(f"/items/{item_id}").get("item", {})
    rec = {"sku": pick(it, "sku"), "brand": pick(it, "brand", "manufacturer"), "name": pick(it, "name")}
    cache[item_id] = (time.time(), rec)
    return rec


def find_po(number):
    body = zget("/purchaseorders", search_text=number, per_page=50)
    hit = next((p for p in body.get("purchaseorders", [])
                if str(p.get("purchaseorder_number", "")).upper() == number), None)
    if not hit:
        return None
    doc = zget(f"/purchaseorders/{hit['purchaseorder_id']}").get("purchaseorder", {})
    return {"type": "PO", "number": pick(doc, "purchaseorder_number") or number,
            "vendor": pick(doc, "vendor_name"), "date": pick(doc, "date"),
            "location": pick(doc, "location_name", "warehouse_name", "branch_name"),
            "lines": doc.get("line_items", [])}


def find_pr(number):
    body = zget("/purchasereceives", search_text=number, per_page=50)
    lst = body.get("purchasereceives") or body.get("purchase_receives") or []
    hit = next((r for r in lst
                if str(pick(r, "receive_number", "purchasereceive_number")).upper() == number), None)
    if not hit:
        return None
    res = zget(f"/purchasereceives/{pick(hit, 'receive_id', 'purchasereceive_id')}")
    doc = res.get("purchasereceive") or res.get("purchase_receive") or {}
    return {"type": "PR", "number": pick(doc, "receive_number", "purchasereceive_number") or number,
            "vendor": pick(doc, "vendor_name"), "date": pick(doc, "date"),
            "location": pick(doc, "location_name", "warehouse_name", "branch_name"),
            "lines": doc.get("line_items", [])}


def brand_from_name(name):
    w = str(name or "").split()
    if not w or w[0][0].isdigit():
        return ""
    if len(w) > 1 and f"{w[0]} {w[1]}".lower() in TWO_WORD:
        return f"{w[0]} {w[1]}"
    return w[0].rstrip(",;:")


# ---------------- short label names ----------------
COLOURS = ["matte black", "glossy white", "bright white", "silver shadow", "classic white", "chrome gloss",
           "black", "white", "red", "yellow", "blue", "green", "grey", "gray", "brown", "silver", "chrome",
           "champagne", "zinc", "gold", "ivory", "beige", "sable", "silk", "orange", "pink", "purple", "rose gold",
           "graphite", "anthracite", "walnut", "teak", "oak", "natural"]
UNIT = r"(?:mm|cm|m|meters?|metre|ft|feet|inch|in|\"|kg|g|gm|l|ltr|litre|ml|w|watt|v|a|amp|ah|sqmm|sq\s?mm|tb|gb|mbps|hp|nos|pcs|pack|set|module|pole|core)"
MEASURE = re.compile(rf"(?<![\w.])(\d+(?:[.,/⁄]\d+)?(?:\s?[xX×]\s?\d+(?:[.,/⁄]\d+)?)*\s?{UNIT}\b\.?|\d+(?:\s\d)?/\d+\s?\"?|\d+(?:\.\d+)?\")", re.I)
CODE = re.compile(r"^(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9]+(?:[-/.][A-Za-z0-9]+)*$|^[A-Z]{1,4}(?:-[A-Z0-9]+)+$|^\d{5,}$")
GENERIC = {"with", "for", "and", "the", "of", "in", "&", "|", "-", "–", "x", "a", "to", "pack", "set", "series",
           "new", "premium", "pro", "plus", "heavy", "duty"}


def brand_of(name):
    w = name.split()
    if not w or w[0][0].isdigit():
        return ""
    if len(w) > 1 and f"{w[0]} {w[1]}".lower() in TWO_WORD:
        return f"{w[0]} {w[1]}"
    return w[0].rstrip(",;:")


def tokens(s):
    return [t.strip(",;:()[]") for t in re.split(r"[\s,|]+", s) if t.strip(",;:()[]")]


def is_code(t):
    if not CODE.match(t):
        return False
    if MEASURE.fullmatch(t) or re.fullmatch(r"\d+(\.\d+)?(mm|cm|m|kg|g|l|w|v|a|ah|tb|gb|mbps|hp)", t, re.I):
        return False      # 125mm, 12W, 2TB are sizes, not model codes
    if re.fullmatch(r"\d+(st|nd|rd|th|x|pc|pcs|pin|way|in1|in-1)", t, re.I):
        return False
    if re.fullmatch(r"\d+-[A-Za-z]+", t):      # 2-Door, 10-Port, 3-Core are descriptions
        return False
    if re.fullmatch(r"(3P\+N\+E\+FP|P[HZ]\d)", t, re.I):
        return False
    return True


def short_name(name, max_len=40):
    name = " ".join(str(name or "").replace("–", "-").replace("—", "-").split())
    brand = brand_of(name)
    rest = name[len(brand):].strip() if brand else name

    toks = tokens(rest)
    codes = []
    for i, t in enumerate(toks):
        nxt = toks[i + 1].lower() if i + 1 < len(toks) else ""
        if t.isdigit() and nxt in {"rpm", "mah", "lumens", "lm", "nos", "pcs", "btu", "mbps"}:
            continue
        model_no = i < 3 and re.fullmatch(r"\d{2,4}", t) and not MEASURE.match(f"{t} {nxt}")
        if is_code(t) or model_no:
            # join "KA 5632" style: short letters word followed by digits
            if i and re.fullmatch(r"[A-Z]{1,3}", toks[i - 1]) and t.isdigit():
                t = f"{toks[i - 1]} {t}"
            if t not in codes:
                codes.append(t)

    if any(re.search(r"[A-Za-z]", c) for c in codes):
        codes = [c for c in codes if not re.fullmatch(r"\d{1,4}", c)]   # "Hi Slide 50" + HS50R2 -> keep HS50R2
    if codes:
        parts = [codes[0]]
        if len(codes) > 1 and codes[-1] != codes[0]:
            parts.append(codes[-1])
        out = " ".join([brand] + parts) if brand else " ".join(parts)
    else:
        # no model code: brand + first words of the product + sizes + colour
        head = re.split(r"\s[-|]\s|,|\(", rest)[0]
        words = [w for w in head.split() if w.lower() not in GENERIC and not MEASURE.fullmatch(w)][:3]
        out = " ".join([brand] + words) if brand else " ".join(words)
        first = variant_bits(name, exclude=out)[:1]      # main size, e.g. "1 L", "20 Kg"
        if first:
            out = f"{out} {first[0]}"
    extras = variant_bits(name, exclude=out)
    return clip(out, max_len), extras


def variant_bits(name, exclude=""):
    """Sizes and colour, used only when the short name alone isn't unique."""
    bits = []
    for m in MEASURE.finditer(name):
        v = " ".join(m.group(0).split())
        if v.lower() not in exclude.lower() and v not in bits:
            bits.append(v)
    low = name.lower()
    for c in COLOURS:
        if re.search(rf"\b{re.escape(c)}\b", low) and c not in " ".join(bits).lower():
            bits.append(c.title())
            break
    return bits


def clip(s, n):
    return s if len(s) <= n else s[:n - 1].rstrip(" -,/") + "…"


def short_names(names):
    """Short name per item; adds sizes/colour only where two items would otherwise look the same."""
    base = [short_name(n) for n in names]
    out = [b[0] for b in base]
    for extra_count in range(1, 4):
        seen = {}
        for i, s in enumerate(out):
            seen.setdefault(s.lower(), []).append(i)
        dup = [ix for ix in seen.values() if len(ix) > 1]
        if not dup:
            break
        for group in dup:
            for i in group:
                out[i] = " ".join([base[i][0]] + base[i][1][:extra_count])
    # last resort: add the first word that only this item's name has (Horizontal / Square, Coarse / Fine)
    seen = {}
    for i, s in enumerate(out):
        seen.setdefault(s.lower(), []).append(i)
    for group in (g for g in seen.values() if len(g) > 1):
        word_sets = {i: set(w.lower() for w in tokens(names[i])) for i in group}
        for i in group:
            others = set().union(*(word_sets[j] for j in group if j != i))
            uniq = [w for w in tokens(names[i]) if w.lower() not in others and w.lower() not in GENERIC]
            if uniq:
                out[i] = f"{out[i]} {uniq[0]}"
    return out


def lookup(q):
    number = q.strip().upper()
    if number.startswith("PR"):
        doc = find_pr(number)
    elif number.startswith("PO"):
        doc = find_po(number)
    else:
        doc = find_po(number) or find_pr(number)
    if not doc:
        raise ZohoError(f"No PO or PR found with number {number}.")

    merged = {}
    for l in doc["lines"]:
        item_id = str(pick(l, "item_id"))
        key = item_id or pick(l, "sku", "name")
        qty = float(pick(l, "quantity_received", "quantity") or 0)
        if key in merged:
            merged[key]["qty"] += qty
            continue
        merged[key] = {"item_id": item_id, "name": pick(l, "name", "item_name"), "sku": pick(l, "sku"),
                       "brand": "", "qty": qty, "unit": pick(l, "unit"),
                       "location": pick(l, "location_name", "warehouse_name") or doc["location"]}
    items = list(merged.values())

    cache = _STORE.items
    get_token()  # refresh once here, not inside the worker threads

    def enrich(it):
        if not it["item_id"]:
            return
        try:
            rec = get_item(it["item_id"], cache)
            it["sku"] = it["sku"] or rec["sku"]
            it["brand"] = rec["brand"]
            it["name"] = it["name"] or rec["name"]
        except Exception:
            pass

    with ThreadPoolExecutor(max_workers=4) as ex:
        list(ex.map(enrich, items))
    for it in items:
        it["brand"] = it["brand"] or brand_from_name(it["name"])
    doc["location"] = doc["location"] or next((i["location"] for i in items if i["location"]), "")
    for it, short in zip(items, short_names([i["name"] for i in items])):
        it["short"] = short
    doc["items"] = items
    return doc



def looks_like_document(q):
    return re.fullmatch(r"(PO|PR)[-\s]?\d{3,}", q.strip().upper()) is not None


def search_items(q):
    """Items in the inventory whose name or SKU matches what was typed."""
    q = q.strip()
    found = {}
    calls = [{"search_text": q}]
    if re.fullmatch(r"[A-Za-z0-9]{4,8}", q):
        calls.insert(0, {"sku": q.upper()})
    for params in calls:
        try:
            body = zget("/items", per_page=200, **params)
        except ZohoError:
            continue
        for it in body.get("items", []):
            if str(it.get("status", "active")).lower() != "active":
                continue
            found.setdefault(str(it.get("item_id") or it.get("sku")), it)
    items = []
    for it in found.values():
        name = pick(it, "name", "item_name")
        brand = pick(it, "brand", "manufacturer") or brand_from_name(name)
        qty = pick(it, "stock_on_hand", "available_stock", "actual_available_stock") or 0
        items.append({"name": name, "sku": pick(it, "sku"), "brand": brand, "where": brand,
                      "qty": float(qty), "unit": pick(it, "unit"), "copies": 1})
    items.sort(key=lambda i: i["name"].lower())
    for it, short in zip(items, short_names([i["name"] for i in items])):
        it["short"] = short
    return {"kind": "search", "tag": "", "title": q,
            "subtitle": f"{len(items)} item{'' if len(items) == 1 else 's'} matching “{q}”", "items": items}


def find(q):
    if looks_like_document(q):
        doc = lookup(q)
        items = [{"name": i["name"], "sku": i["sku"], "brand": i["brand"], "short": i["short"],
                  "where": i["location"] or doc["location"], "qty": i["qty"], "unit": i["unit"],
                  "copies": max(0, int(round(i["qty"])))} for i in doc["items"]]
        return {"kind": "doc", "tag": doc["type"], "title": doc["number"],
                "subtitle": " · ".join(x for x in [doc["vendor"], doc["location"], doc["date"]] if x),
                "items": items}
    return search_items(q)


# ---------------- one-time setup ----------------
def setup_screen():
    st.title("Connect Label Print to Zoho")
    if not (CLIENT_ID and CLIENT_SECRET):
        st.error("Add ZOHO_CLIENT_ID and ZOHO_CLIENT_SECRET in the app's Secrets first, then reload.")
        st.stop()
    st.markdown(
        "1. In [api-console.zoho.in](https://api-console.zoho.in), open your Self Client → **Generate Code**.\n"
        "2. Scope: `ZohoInventory.purchaseorders.READ,ZohoInventory.purchasereceives.READ,ZohoInventory.items.READ`\n"
        "3. Time duration 10 minutes, any description, **Create**, choose HomeRun Commerce if asked, copy the code.")
    code = st.text_input("Paste the code here")
    if st.button("Get refresh token", type="primary") and code.strip():
        r = requests.post(f"{ACCOUNTS}/oauth/v2/token", params={
            "grant_type": "authorization_code", "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET, "code": code.strip()}, timeout=20)
        body = r.json() if r.content else {}
        if body.get("refresh_token"):
            st.success("Refresh token ready. Copy it into Secrets as ZOHO_REFRESH_TOKEN, save, and the app restarts.")
            st.code(body["refresh_token"], language=None)
        elif body.get("error") == "invalid_code":
            st.error("That code expired or was already used. Generate a new code and paste it within 10 minutes.")
        elif body.get("error") == "invalid_client":
            st.error("Zoho didn't accept the client ID or secret. Check them in Secrets.")
        else:
            st.error(f"Zoho replied: {body.get('error', r.status_code)}")
    st.stop()



# ---------------- labels page (table, preview, print) ----------------
LABELS_HTML = r"""<!DOCTYPE html><html><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Source+Sans+3:wght@400;600;700;800&display=swap" rel="stylesheet">
<script src="https://cdnjs.cloudflare.com/ajax/libs/qrcode-generator/1.4.4/qrcode.min.js"></script>
<style>
*,*::before,*::after{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;font:15px/1.45 "Source Sans 3",system-ui,-apple-system,"Segoe UI",sans-serif;color:#0F172A;background:#EEF2F6}
.num{font-family:ui-monospace,"SF Mono",Consolas,monospace}
.card{background:#fff;border:1px solid #E2E8F0;border-radius:14px;padding:20px}
.head{display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap}
.title{display:flex;align-items:center;gap:8px}
.tag{background:#DCFCE7;color:#166534;font-size:12px;font-weight:700;padding:2px 8px;border-radius:6px}
h2{margin:0;font-size:20px;font-weight:700}
.sub{color:#475569;font-size:14px;margin-top:2px}
.stat{text-align:right}.stat b{display:block;font-family:ui-monospace,"SF Mono",Consolas,monospace;font-size:30px;line-height:1.1;font-weight:700}.stat span{color:#64748B;font-size:13px}
.bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:14px 0 10px}
button{font:inherit;cursor:pointer;border:1px solid #CBD5E1;background:#fff;color:#0F172A;border-radius:10px;min-height:40px;padding:0 14px;font-weight:600}
button:hover{background:#F8FAFC;border-color:#94A3B8}
button:focus-visible,input:focus-visible{outline:2px solid #2563EB;outline-offset:2px}
button.primary{background:#0F172A;border-color:#0F172A;color:#fff;font-weight:700;min-height:46px;padding:0 22px}
button.primary:hover{background:#1E293B;border-color:#1E293B}
button:disabled{opacity:.5;cursor:not-allowed}
.count{color:#64748B;font-size:13px}
.filter{margin-left:auto;width:220px;min-height:40px;border:1px solid #CBD5E1;border-radius:10px;padding:0 12px;font:inherit}
.tbl{border:1px solid #CBD5E1;border-radius:6px;max-height:500px;overflow:auto}
table{width:100%;border-collapse:collapse;min-width:760px}
th{position:sticky;top:0;background:#F1F5F9;text-align:center;font-size:14px;font-weight:700;color:#0F172A;padding:11px 12px;border-bottom:1px solid #CBD5E1;border-right:1px solid #E2E8F0;z-index:1}
th:last-child{border-right:0}
th.r,td.r{text-align:right}
td{padding:10px 12px;border-bottom:1px solid #E2E8F0;border-right:1px solid #E2E8F0;vertical-align:middle}
td:last-child{border-right:0}
tbody tr:hover td{background:#F8FAFC}
tr:last-child td{border-bottom:0}
tr.off td:not(.chk){opacity:.45}
td.chk{width:44px;text-align:center}td.chk input{width:16px;height:16px;accent-color:#0F172A;cursor:pointer}
td.item{max-width:420px}
.lt{display:flex;align-items:center;gap:6px;margin-top:4px;color:#6B7280;font-size:12px}
.lt input{flex:1;min-width:0;border:1px dashed transparent;border-radius:6px;padding:2px 6px;font:inherit;color:#2563EB;background:transparent}
.lt input:hover{border-color:#D1D5DB}.lt input:focus{border-style:solid;border-color:#2563EB;background:#fff;color:#111827}
td.sku{font-family:ui-monospace,"SF Mono",Consolas,monospace;font-size:13px;text-align:center}
td.where{color:#334155;font-size:14px}
td.qty{white-space:nowrap;font-family:ui-monospace,"SF Mono",Consolas,monospace}
td.cp{width:120px}
td.cp{text-align:center}
td.cp input{width:96px;min-height:36px;border:1px solid #CBD5E1;border-radius:8px;text-align:right;padding:0 10px;font:inherit;font-family:ui-monospace,"SF Mono",Consolas,monospace}
.link{background:none;border:0;padding:0;min-height:0;color:#2563EB;font-size:12px;font-weight:500;margin-top:4px;display:block}
.link:hover{background:none;text-decoration:underline}
.foot{display:flex;flex-wrap:wrap;align-items:center;gap:12px;margin-top:14px}
.settings{background:#F8FAFC;border:1px solid #E2E8F0;border-radius:10px;padding:12px;margin-top:10px;display:flex;flex-wrap:wrap;gap:16px;align-items:center;font-size:13px}
.settings label{display:flex;align-items:center;gap:6px;cursor:pointer}
h3{font-size:18px;font-weight:700;margin:24px 0 2px}
.hint{color:#64748B;font-size:13px;margin:0}
.pv{display:flex;flex-wrap:wrap;gap:12px;padding:14px;background:#EEF2F6;border-radius:10px;margin-top:8px;max-height:460px;overflow:auto;align-items:flex-start}
.pvi{display:flex;flex-direction:column;align-items:center;gap:4px}
.pvi .label{background:#fff;box-shadow:0 0 0 1px #D1D5DB;color:#000}
.pvi small{color:#374151;font-size:12px;font-weight:600}
.pvi small span{color:#6B7280;font-weight:400;font-family:ui-monospace,Consolas,monospace}
.empty{color:#6B7280;padding:24px;text-align:center;width:100%}
.page{width:3.98in;height:1in;display:flex;background:#fff;color:#000;flex:none;box-shadow:0 0 0 1px #D1D5DB}
.label{width:1.99in;height:1in;display:flex;flex-direction:column;align-items:center;padding:.07in .07in 0;overflow:hidden;font-family:Helvetica,Arial,sans-serif;text-align:center}
.label svg{width:.5in;height:.5in;flex:none}
.label .t{margin-top:.03in;line-height:1.12;overflow:hidden;display:-webkit-box;-webkit-box-orient:vertical}
</style></head><body>
<div class="card" id="app"></div>
<script>
const DATA = __PAYLOAD__;
const LABEL_CSS = `@page{size:3.98in 1in;margin:0}*{box-sizing:border-box}html,body{margin:0;background:#fff}
.page{width:3.98in;height:1in;display:flex;break-after:page;page-break-after:always}.page:last-child{break-after:auto;page-break-after:auto}
.label{width:1.99in;height:1in;display:flex;flex-direction:column;align-items:center;padding:.07in .07in 0;overflow:hidden;font-family:Helvetica,Arial,sans-serif;text-align:center;color:#000}
.label svg{width:.5in;height:.5in;flex:none}.label .t{margin-top:.03in;line-height:1.12;overflow:hidden;display:-webkit-box;-webkit-box-orient:vertical}
@media screen{body{background:#E5E7EB;padding:16px;display:flex;flex-direction:column;gap:8px;align-items:center}.page{background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.2)}}`;
const $ = s => document.querySelector(s);
const el = (t,c,x) => { const e=document.createElement(t); if(c) e.className=c; if(x!==undefined) e.textContent=x; return e; };
let mode = "short", filterText = "";
const items = DATA.items.map(i => ({...i, on: !!i.sku && i.copies > 0, text: null}));
function auto(i){ if(mode==="name") return i.name; if(mode==="skubrand") return [i.sku,i.brand].filter(Boolean).join(" · "); return i.short||i.name; }
const txt = i => i.text ?? auto(i);
const visible = () => items.filter(i => !filterText || (i.name+" "+i.sku+" "+i.where).toLowerCase().includes(filterText));
const fmt = n => Number.isInteger(n) ? n : +n.toFixed(2);

function render(){
  const app = $("#app"); app.textContent = "";
  const head = el("div","head"), L = el("div"), t = el("div","title");
  if (DATA.tag) t.appendChild(el("span","tag",DATA.tag));
  t.appendChild(el("h2","",DATA.title)); L.append(t, el("div","sub",DATA.subtitle));
  const st = el("div","stat"); st.id="stat"; head.append(L, st); app.appendChild(head);

  const bar = el("div","bar"), b = (x,f) => { const e=el("button","",x); e.type="button"; e.onclick=f; return e; };
  bar.append(
    b("Select all", () => { visible().forEach(i => i.on = !!i.sku); render(); }),
    b("Select none", () => { visible().forEach(i => i.on = false); render(); }),
    b("Reset copies", () => { visible().forEach(i => i.copies = DATA.kind==="doc" ? Math.max(0,Math.round(i.qty)) : 1); render(); }),
    b("Set all to 1", () => { visible().forEach(i => i.copies = 1); render(); }));
  const cnt = el("span","count"); cnt.id="cnt"; bar.appendChild(cnt);
  const fi = el("input","filter"); fi.placeholder="Filter rows..."; fi.value=filterText; fi.setAttribute("aria-label","Filter rows");
  fi.oninput = () => { filterText = fi.value.trim().toLowerCase(); drawRows(); upd(); };
  bar.appendChild(fi); app.appendChild(bar);

  const box = el("div","tbl"), table = el("table"), thead = el("thead"), hr = el("tr");
  [["",""],["Item",""],["SKU",""],["Where",""],["Qty","r"],["Copies",""]].forEach(([h,c]) => hr.appendChild(el("th",c,h)));
  thead.appendChild(hr); table.appendChild(thead); const tb = el("tbody"); tb.id="rows"; table.appendChild(tb);
  box.appendChild(table); app.appendChild(box);

  const foot = el("div","foot");
  const ls = el("button","link","Label settings · 3.98 × 1 in · 2-up"); ls.type="button"; ls.style.marginTop="0";
  const pb = el("button","primary"); pb.id="pb"; pb.type="button"; pb.onclick = printLabels;
  foot.append(ls, pb); app.appendChild(foot);
  const set = el("div","settings"); set.hidden = true;
  set.appendChild(el("strong","","Text under the QR:"));
  [["short","Short name"],["name","Full item name"],["skubrand","SKU + brand"]].forEach(([v,l]) => {
    const lab = el("label"), r = el("input"); r.type="radio"; r.name="mode"; r.value=v; r.checked = mode===v;
    r.onchange = () => { mode = v; items.forEach(i => i.text = null); drawRows(); upd(); };
    lab.append(r, document.createTextNode(l)); set.appendChild(lab); });
  ls.onclick = () => { set.hidden = !set.hidden; };
  app.appendChild(set);

  app.appendChild(el("h3","","Label preview"));
  app.appendChild(el("p","hint","One label per item at real size (1.99 × 1 in), with how many copies print. Printing puts two labels on each 3.98 × 1 in page."));
  const pv = el("div","pv"); pv.id="pv"; app.appendChild(pv);
  drawRows(); upd();
}

function drawRows(){
  const tb = $("#rows"); tb.textContent = "";
  const list = visible();
  if (!list.length){ const tr=el("tr"), td=el("td","empty", items.length ? "No rows match the filter." : "Nothing found."); td.colSpan=6; tr.appendChild(td); tb.appendChild(tr); return; }
  list.forEach(i => {
    const tr = el("tr", i.on ? "" : "off");
    const c0 = el("td","chk"), cb = el("input"); cb.type="checkbox"; cb.checked=i.on; cb.disabled=!i.sku;
    cb.setAttribute("aria-label","Print "+(i.sku||i.name)); cb.onchange = () => { i.on = cb.checked; tr.className = i.on ? "" : "off"; upd(); };
    c0.appendChild(cb);
    const c1 = el("td","item"); c1.appendChild(el("div","",i.name));
    const lt = el("div","lt"); lt.appendChild(el("span","","Label:"));
    const li = el("input"); li.value = txt(i); li.setAttribute("aria-label","Label text for "+i.sku);
    li.oninput = () => { i.text = li.value; upd(); }; lt.appendChild(li); c1.appendChild(lt);
    const c5 = el("td","cp"), ci = el("input"); ci.type="number"; ci.min=0; ci.max=999; ci.value=i.copies; ci.setAttribute("aria-label","Copies of "+i.sku);
    ci.oninput = () => { i.copies = Math.max(0, Math.min(999, parseInt(ci.value)||0)); upd(); };
    const ca = el("button","link","Copy to all"); ca.type="button"; ca.onclick = () => { visible().forEach(x => x.copies = i.copies); drawRows(); upd(); };
    c5.append(ci, ca);
    tr.append(c0, c1, el("td","sku",i.sku||"—"), el("td","where",i.where||""), el("td","qty r", fmt(i.qty)+(i.unit?" "+i.unit:"")), c5);
    tb.appendChild(tr);
  });
}

function labelList(){ const a=[]; items.forEach(i => { if(i.on && i.sku && i.copies>0) for(let k=0;k<i.copies;k++) a.push(i); }); return a; }
function upd(){
  const a = labelList(), n = a.length, sel = items.filter(i => i.on && i.copies>0).length;
  const st = $("#stat"); st.textContent=""; st.append(el("b","",String(n)), el("span","",`labels · ${sel} item${sel===1?"":"s"}`));
  $("#cnt").textContent = `${items.filter(i=>i.on).length} of ${items.length} selected`;
  const pb = $("#pb"); pb.disabled = !n; pb.textContent = n ? `Print ${n} label${n===1?"":"s"}` : "Print labels";
  const pv = $("#pv"); pv.innerHTML = "";
  const chosen = items.filter(i => i.on && i.sku && i.copies > 0);
  if (!chosen.length){ pv.appendChild(el("div","empty","No labels selected.")); return; }
  pv.innerHTML = chosen.map(i => `<div class="pvi">${labelHTML(i)}<small>× ${i.copies} <span>${esc(i.sku)}</span></small></div>`).join("");
}

const qrCache = {};
function qrSVG(s){
  if(!qrCache[s]){ const q=qrcode(0,"M"); q.addData(s); q.make(); const n=q.getModuleCount(); let d="";
    for(let y=0;y<n;y++) for(let x=0;x<n;x++) if(q.isDark(y,x)) d+=`M${x+1} ${y+1}h1v1h-1z`;
    qrCache[s] = `<svg viewBox="0 0 ${n+2} ${n+2}" shape-rendering="crispEdges"><path d="${d}"/></svg>`; }
  return qrCache[s];
}
const esc = s => String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
function labelHTML(i){
  const t = (txt(i)||"").trim(), len = t.length, pt = len<=60?8:len<=75?7.5:len<=90?7:6.5;
  return `<div class="label">${qrSVG(i.sku)}${t?`<div class="t" style="font-size:${pt}pt;-webkit-line-clamp:${pt<7?3:2}">${esc(t)}</div>`:""}</div>`;
}
function pagesHTML(a){ let h=""; for(let p=0;p<a.length;p+=2) h += `<div class="page">${labelHTML(a[p])}${a[p+1]?labelHTML(a[p+1]):""}</div>`; return h; }

function printLabels(){
  const a = labelList(); if(!a.length) return;
  const html = `<!DOCTYPE html><html><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Source+Sans+3:wght@400;600;700;800&display=swap" rel="stylesheet"><title>${esc(DATA.title)} · ${a.length} labels</title><style>${LABEL_CSS}</style></head>
<body>${pagesHTML(a)}<script>window.onload=()=>setTimeout(()=>window.print(),300)<\/script></body></html>`;
  const url = URL.createObjectURL(new Blob([html], {type:"text/html"}));
  const w = window.open(url, "_blank");
  if (!w){ // pop-up blocked: print from here instead
    const f = document.createElement("iframe"); f.style.cssText="position:fixed;width:0;height:0;border:0";
    document.body.appendChild(f); f.contentDocument.open(); f.contentDocument.write(html.replace("window.onload","window.__x")); f.contentDocument.close();
    setTimeout(() => f.contentWindow.print(), 400);
  }
}
render();
</script></body></html>"""


def show_labels(result):
    payload = json.dumps(result, ensure_ascii=False).replace("</", "<\\/")
    rows = min(len(result["items"]), 7)
    height = 230 + max(rows, 1) * 72 + 520
    components.html(LABELS_HTML.replace("__PAYLOAD__", payload), height=height, scrolling=True)


# ---------------- scanning with the camera ----------------
def decode_image(file):
    try:
        import cv2
        import numpy as np
    except ImportError:
        return ""
    img = cv2.imdecode(np.frombuffer(file.getvalue(), np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return ""
    text, _, _ = cv2.QRCodeDetector().detectAndDecode(img)
    if text:
        return text.strip()
    try:
        ok, info, _, _ = cv2.barcode.BarcodeDetector().detectAndDecode(img)
        vals = [v for v in (info if isinstance(info, (list, tuple)) else [info]) if v]
        return vals[0].strip() if vals else ""
    except Exception:
        return ""


# ---------------- app ----------------
if APP_PASSWORD and not st.session_state.get("authed"):
    st.subheader("Label Print")
    pw = st.text_input("Password", type="password")
    if pw:
        if pw == APP_PASSWORD:
            st.session_state.authed = True
            st.rerun()
        st.error("Wrong password.")
    st.stop()

if not REFRESH_TOKEN:
    setup_screen()


def on_search():
    st.session_state.run_q = st.session_state.q


def on_clear():
    st.session_state.q = ""
    st.session_state.last_q = ""
    st.session_state.pop("result", None)
    st.session_state.scan = False


def on_scan():
    st.session_state.scan = not st.session_state.get("scan", False)


with st.form("search", border=False):
    c1, c2, c3, c4 = st.columns([10, 1.4, 1.1, 1.1], vertical_alignment="bottom", gap="small")
    c1.text_input("Search", key="q", label_visibility="collapsed",
                  placeholder="PO / PR number, SKU or item name")
    c2.form_submit_button("Search", type="primary", on_click=on_search, width="stretch")
    c3.form_submit_button("Scan", on_click=on_scan, width="stretch")
    c4.form_submit_button("Clear", on_click=on_clear, width="stretch")
st.markdown('<p class="lp-hint">A scanner gun works straight into this box. Document number → its line items '
            'with document quantity. SKU or item name → matching items from the inventory, 1 copy each.</p>',
            unsafe_allow_html=True)
st.markdown('<div class="lp-title">Label Print</div><p class="lp-sub">QR labels for POs, PRs and any item in Zoho · 3.98 × 1 in, two across.</p>',
            unsafe_allow_html=True)

if st.session_state.get("scan"):
    shot = st.camera_input("Point the camera at a QR code or barcode", key="cam")
    if shot is not None:
        code = decode_image(shot)
        if code:
            st.session_state.scan = False
            st.session_state.run_q = code
            st.session_state.pop("cam", None)
            st.rerun()
        st.warning("Couldn’t read a code in that photo. Hold it closer and steady, then take another.")

q = st.session_state.pop("run_q", "").strip()
# Enter in the box (or a scanner gun's Enter) submits the form too: run a search when the text changed
typed = st.session_state.get("q", "").strip()
if not q and typed and typed != st.session_state.get("last_q"):
    q = typed
if q:
    st.session_state.last_q = q
if q:
    try:
        with st.spinner("Fetching from Zoho…"):
            st.session_state.result = find(q)
    except ZohoError as e:
        st.session_state.pop("result", None)
        st.error(str(e))
    except requests.RequestException:
        st.session_state.pop("result", None)
        st.error("Couldn't reach Zoho. Try again in a moment.")

result = st.session_state.get("result")
if result:
    if not result["items"]:
        st.info(f"Nothing in Zoho matches “{result['title']}”. Try part of the name, or the SKU.")
    else:
        show_labels(result)
