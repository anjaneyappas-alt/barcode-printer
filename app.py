"""Label Print: search a Zoho Inventory PO or PR, edit label text and copies,
download a PDF of QR labels (3.98 x 1 in, two across) and print it."""
import io
import os
import sys
import time
import types
from concurrent.futures import ThreadPoolExecutor

import re

import pandas as pd
import requests
import streamlit as st
from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib.units import inch
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas

st.set_page_config(page_title="Label Print", page_icon="🏷️", layout="wide")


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

PAGE_W, PAGE_H = 3.98 * inch, 1.0 * inch
LABEL_W = PAGE_W / 2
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


# ---------------- PDF ----------------
def fit_lines(text, font, size, width, max_lines):
    """Wrap text to at most max_lines; cut the last line with … if it doesn't fit."""
    lines = simpleSplit(text, font, size, width)
    if len(lines) <= max_lines:
        return lines
    lines = lines[:max_lines]
    last = lines[-1]
    while last and pdfmetrics.stringWidth(last + "…", font, size) > width:
        last = last[:-1]
    lines[-1] = last.rstrip(" ,-(") + "…"
    return lines


def draw_label(c, x, sku, text):
    """QR (SKU) centred on top, text centred underneath, like the HomeRun labels."""
    qr = 0.5 * inch
    top = 0.07 * inch
    w = QrCodeWidget(sku, barLevel="M")
    x0, y0, x1, y1 = w.getBounds()
    d = Drawing(qr, qr, transform=[qr / (x1 - x0), 0, 0, qr / (y1 - y0), 0, 0])
    d.add(w)
    renderPDF.draw(d, c, x + (LABEL_W - qr) / 2, PAGE_H - top - qr)

    text = " ".join(str(text or "").split())
    if not text:
        return
    width = LABEL_W - 0.14 * inch
    # Largest size that fits in 2 lines, else 3 small lines with … at the end
    for size, max_lines in ((8, 2), (7.5, 2), (7, 2), (6.5, 3)):
        lines = simpleSplit(text, "Helvetica", size, width)
        if len(lines) <= max_lines:
            break
    else:
        lines = fit_lines(text, "Helvetica", size, width, max_lines)
    lead = size * 1.12
    y = PAGE_H - top - qr - 0.025 * inch - size
    c.setFont("Helvetica", size)
    for line in lines:
        c.drawCentredString(x + LABEL_W / 2, y, line)
        y -= lead


def preview_images(pdf_bytes, max_pages=10, scale=2.2):
    """Render the first pages of the real PDF so the preview is exactly what prints."""
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        return [doc[i].render(scale=scale).to_pil() for i in range(min(len(doc), max_pages))], len(doc)
    finally:
        doc.close()


def make_pdf(labels):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(PAGE_W, PAGE_H))
    c.setTitle("Labels")
    for i in range(0, len(labels), 2):
        for j, (sku, text) in enumerate(labels[i:i + 2]):
            draw_label(c, j * LABEL_W, sku, text)
        c.showPage()
    c.save()
    return buf.getvalue()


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


# ---------------- app ----------------
if APP_PASSWORD and not st.session_state.get("authed"):
    st.title("Label Print")
    pw = st.text_input("Password", type="password")
    if pw:
        if pw == APP_PASSWORD:
            st.session_state.authed = True
            st.rerun()
        st.error("Wrong password.")
    st.stop()

if not REFRESH_TOKEN:
    setup_screen()

st.title("Label Print")

TEXT_MODES = ["Short name", "Full item name", "SKU + brand"]


def label_text(i, mode=None):
    mode = mode or st.session_state.get("text_mode", TEXT_MODES[0])
    if mode == "SKU + brand":
        return " · ".join(x for x in [i["sku"], i["brand"]] if x)
    if mode == "Full item name":
        return i["name"]
    return i.get("short") or i["name"]


def on_mode_change():
    if st.session_state.get("doc"):
        st.session_state.table["Label text"] = [label_text(i) for i in st.session_state.doc["items"]]
        st.session_state.ver += 1


with st.form("search", border=False):
    c1, c2 = st.columns([5, 1])
    q = c1.text_input("PO or PR number", placeholder="e.g. PR-07886", label_visibility="collapsed")
    go = c2.form_submit_button("Search", type="primary", width="stretch")
st.caption("A scanner gun works straight into this box. Each item starts with copies = its quantity on the document.")
st.radio("Text under the QR code", TEXT_MODES, key="text_mode", horizontal=True, on_change=on_mode_change)

if go and q.strip():
    try:
        with st.spinner("Fetching from Zoho…"):
            doc = lookup(q)
        st.session_state.doc = doc
        st.session_state.table = pd.DataFrame([{
            "Print": bool(i["sku"]) and i["qty"] > 0,
            "Item": i["name"], "SKU": i["sku"], "Label text": label_text(i),
            "Qty": f"{i['qty']:g} {i['unit']}".strip(),
            "Copies": int(round(i["qty"])),
        } for i in doc["items"]])
        st.session_state.ver = st.session_state.get("ver", 0) + 1
    except ZohoError as e:
        st.error(str(e))
    except requests.RequestException:
        st.error("Couldn't reach Zoho. Try again in a moment.")

doc = st.session_state.get("doc")
if doc:
    df = st.session_state.table
    st.subheader(f"{doc['type']} · {doc['number']}")
    st.caption(" · ".join(x for x in [doc["vendor"], doc["location"], doc["date"]] if x))

    def bulk(action):
        t = st.session_state.table
        if action == "all":
            t["Print"] = t["SKU"].astype(str).str.len() > 0
        elif action == "none":
            t["Print"] = False
        elif action == "reset":
            t["Copies"] = [int(round(i["qty"])) for i in st.session_state.doc["items"]]
        elif action == "one":
            t["Copies"] = 1
        st.session_state.ver += 1  # fresh editor so it shows the new values

    cols = st.columns([1, 1, 1, 1, 3])
    for col, (label, action) in zip(cols, [("Select all", "all"), ("Select none", "none"),
                                           ("Reset copies", "reset"), ("Set all to 1", "one")]):
        col.button(label, key=f"bulk_{action}", on_click=bulk, args=(action,), width="stretch")

    edited = st.data_editor(
        df, key=f"editor_{st.session_state.ver}", hide_index=True, width="stretch",
        disabled=["Item", "SKU", "Qty"],
        column_config={
            "Print": st.column_config.CheckboxColumn(width="small"),
            "Item": st.column_config.TextColumn(width="large"),
            "Label text": st.column_config.TextColumn(width="large", help="Printed under the QR code. Shorten it here if you like."),
            "Copies": st.column_config.NumberColumn(min_value=0, max_value=999, step=1, width="small"),
        })

    st.session_state.table = edited
    rows = edited[(edited["Print"]) & (edited["SKU"].astype(str).str.len() > 0) & (edited["Copies"] > 0)]
    labels = [(str(r["SKU"]), str(r["Label text"] or "").strip())
              for _, r in rows.iterrows() for _ in range(int(r["Copies"]))]
    total = len(labels)
    st.markdown(f"### {total} labels · {len(rows)} of {len(edited)} items")

    if total:
        pdf = make_pdf(labels)
        st.download_button(f"Download {total} labels (PDF)", pdf,
                           file_name=f"labels-{doc['number']}.pdf", mime="application/pdf", type="primary")
        st.caption("Open the PDF and print: your label printer, paper 3.98 × 1 in, scale 100% / Actual size.")

        st.markdown("#### Preview")
        try:
            pages, n_pages = preview_images(pdf)
            st.caption(f"Each strip is one 3.98 × 1 in page (two labels). "
                       + (f"Showing the first {len(pages)} of {n_pages} pages." if n_pages > len(pages) else ""))
            box = st.container(border=True)
            for img in pages:
                box.image(img, width=520)
        except Exception:
            st.caption("Preview isn't available right now; the PDF download still works.")
