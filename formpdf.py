"""PDF side of the app: describe a form, fill + sign it, append receipts, read it back."""

from __future__ import annotations

import datetime as dt
import hashlib
import html
import io
import math
import re
from dataclasses import dataclass
from pathlib import Path

import pymupdf
from PIL import Image, ImageChops, ImageDraw, ImageOps

try:  # iPhone photos
    import pillow_heif

    pillow_heif.register_heif_opener()
except ImportError:
    pass

FORM_PAGE = 0  # the page with the fields; the PDF made keeps only this page of the form
# Signature size at 100 %: an ink box of ~4 cm² (e.g. 4 × 1 cm for a long flat signature,
# 1.7 × 1.3 cm for a compact one), never taller than 1.35 cm or wider than 6 cm.
SIGNATURE_INK_AREA = 3200  # pt²
SIGNATURE_MAX_W, SIGNATURE_MAX_H = 170, 38  # pt, at 100 %
SIGNATURE_SCALES = (0.5, 1.5)  # allowed range for the size control
DATE_FORMAT = "%d-%m-%Y"
SHORT_DATE = "%d.%m.%y"  # for the narrow date columns of the reimbursement form


@dataclass(frozen=True)
class FormSpec:
    """What the app must know about a form beyond its fields, which are read from the PDF itself."""

    title: str  # title of the PDF made, and its first bookmark
    file_prefix: str  # default name of the PDF made: <prefix>_<date>_<destination>.pdf
    # free space above the applicant's signature line (clickable in the UI), the line, and where to centre
    signature_area: pymupdf.Rect
    signature_line_y: float
    signature_center_x: float
    personal_fields: tuple  # kept in the profile and filled in on new forms
    exclusive_pairs: tuple  # checkboxes that exclude each other
    default_checked: tuple = ()  # boxes ticked on a new form
    span_fields: tuple = ()  # dates of the trip, in order: the first and last filled in are shown
    start_fields: tuple = ()  # where the start of the trip's official business is, best first
    place_date_field: str = "Ort, Datum - U"  # gets today's date when the PDF is made
    # The blank form, which everyone downloads from MAX (the MPI MiS intranet): its file name there, and
    # the fingerprint of its fields (fields_fingerprint). The app takes only this version of the form,
    # as the positions above and the field names used in the code belong to it.
    download_name: str = ""
    fields_sha: str = ""


_CLAIM_PAIRS = (  # breakfast included/not, then No/Yes of questions 1-7
    ("Check 07", "Check 08"), ("Check 09", "Check 10"), ("Check 11", "Check 12"), ("Check 13", "Check 14"),
    ("Check 15", "Check 16"), ("Check 17", "Check 18"), ("Check 19", "Check 20"), ("Check 21", "Check 22"),
)
CLAIM = FormSpec(  # 2024_Reisekostenabrechnung-englisch.pdf, after the trip
    title="Reimbursement of travel expenses",
    file_prefix="Reisekosten",
    signature_area=pymupdf.Rect(300, 733, 542, 779),  # above the dotted "Signature of applicant" line
    signature_line_y=775.9,
    signature_center_x=432,  # a bit right of centre, clear of the label
    personal_fields=("Name, Vorname", "Wohnort", "Abteilung", "Kostenstelle"),
    exclusive_pairs=_CLAIM_PAIRS,
    default_checked=tuple(no for no, _ in _CLAIM_PAIRS[1:]),  # "No" to questions 1-7
    span_fields=tuple(f"{i} - Datum" for i in range(1, 6)),
    start_fields=("1 - Dienstgeschäft Beginn Datum", "1 - Datum"),
    download_name="2024_Reisekostenabrechnung-englisch.pdf",
    fields_sha="4d46b623c5d77ff2",
)
REQUEST = FormSpec(  # 2025-Dienstreiseantrag-englisch.pdf, before the trip
    title="Application for permission of a business trip",
    file_prefix="Dienstreiseantrag",
    signature_area=pymupdf.Rect(178, 739, 322, 771.5),  # between "Place, date" and the box's right edge
    signature_line_y=768.5,
    signature_center_x=222,  # above the "(Signature Applicant)" label
    personal_fields=("Name, Vorname", "Abteilung", "Kostenstelle"),
    # BahnCard yes/no, Jobticket yes/no, private car to the station / the entire way, accommodation yes/no
    exclusive_pairs=(("Check 03", "Check 04"), ("Check 08", "Check 09"), ("Check 11", "Check 12"),
                     ("Check 14", "Check 15-1")),
    span_fields=("am/vom", "bis"),
    start_fields=("Datum & Uhrzeit - Anfang", "am/vom"),
    download_name="2025-Dienstreiseantrag-englisch.pdf",
    fields_sha="0d6fdf7aa156055c",
)
FORMS = {"request": REQUEST, "claim": CLAIM}

IMAGE_MAX_PX = 2200  # long side of photos embedded in the output
PAGE_MARGIN = 28  # ~1 cm

_TEXT = pymupdf.PDF_WIDGET_TYPE_TEXT
_CHECK = pymupdf.PDF_WIDGET_TYPE_CHECKBOX
_COMBO = pymupdf.PDF_WIDGET_TYPE_COMBOBOX
_MULTILINE = pymupdf.PDF_TX_FIELD_IS_MULTILINE


def today() -> str:
    return dt.date.today().strftime(DATE_FORMAT)


def place_and_date(place: str) -> str:
    return f"{place.strip()}, {today()}" if place.strip() else today()


def place_from(value: str) -> str:
    return value.split(",", 1)[0].strip() if "," in value else ""


_DATE = re.compile(r"(?<!\d)(\d{1,2})\s*[./-]\s*(\d{1,2})\s*[./-]\s*(\d{4}|\d{2})(?!\d)")
_TIME = re.compile(r"(?<!\d)(\d{1,2})\s*[:h]\s*(\d{2})(?!\d)")


def parse_date(text) -> dt.date | None:
    """The first day-month-year date in a field as people type it: 9/11/26, 09.11.2026, 04-01-2027 8:00…"""
    m = _DATE.search(str(text or ""))
    if not m:
        return None
    day, month, year = map(int, m.groups())
    try:
        return dt.date(year + 2000 if year < 100 else year, month, day)
    except ValueError:
        return None


def parse_time(text) -> str:
    m = _TIME.search(_DATE.sub(" ", str(text or "")))
    return f"{int(m[1])}:{m[2]}" if m else ""


def one_line(text) -> str:
    return " ".join(str(text or "").split())


def claim_from_request(req: dict) -> dict:
    """What the reimbursement form can take from the trip's request: who, where, why, when the official
    business started and ended, and the answers to question 1 (private trip) and 2 (third-party benefits)."""
    v = {k: one_line(req.get(k)) for k in ("Name, Vorname", "Abteilung", "Kostenstelle", "Reiseziel", "Reisezweck")}
    v = {k: x for k, x in v.items() if x}
    for end, field in (("Beginn", "Datum & Uhrzeit - Anfang"), ("Ende", "Datum & Uhrzeit - Ende")):
        if day := parse_date(req.get(field)):
            v[f"1 - Dienstgeschäft {end} Datum"] = day.strftime(SHORT_DATE)
        if time := parse_time(req.get(field)):
            v[f"1 - Dienstgeschäft {end} Uhrzeit"] = time
    if req.get("Check 01"):  # the business trip is combined with a private trip
        v.update({"Check 09": False, "Check 10": True})
        span = " – ".join(x for x in (one_line(req.get("DR von")), one_line(req.get("DR bis"))) if x)
        v["1. Zusatz"] = f"Private trip {span}" if span else ""
    if req.get("Check 15-2"):  # travel or accommodation paid by a third party
        v.update({"Check 11": False, "Check 12": True})
    return v


# --------------------------------------------------------------------------- form


def describe_form(template: Path, spec: FormSpec) -> dict:
    """Widget geometry (in % of the page), for the web UI."""
    with pymupdf.open(template) as doc:
        page = doc[FORM_PAGE]
        W, H = page.rect.width, page.rect.height
        fields = []
        for w in page.widgets():
            if w.field_type not in (_TEXT, _CHECK, _COMBO):
                continue
            r = w.rect
            f = {
                "name": w.field_name,
                "x": r.x0 / W * 100,
                "y": r.y0 / H * 100,
                "w": r.width / W * 100,
                "h": r.height / H * 100,
                "hPt": r.height,
                "fontsize": w.text_fontsize or 0,
            }
            if w.field_type == _CHECK:
                f["type"] = "checkbox"
            elif w.field_type == _COMBO:
                f["type"] = "combobox"
                f["choices"] = list(w.choice_values or [])
            else:
                f["type"] = "text"
                f["multiline"] = bool(w.field_flags & _MULTILINE)
            fields.append(f)
        return {
            "pageWidthPt": W,
            "pageHeightPt": H,
            "fields": fields,
            "signatureBox": rect_pct(spec.signature_area, page.rect),
        }


def rect_pct(r: pymupdf.Rect, page: pymupdf.Rect) -> dict:
    return {"x": r.x0 / page.width * 100, "y": r.y0 / page.height * 100,
            "w": r.width / page.width * 100, "h": r.height / page.height * 100}


def clamp_scale(scale) -> float:
    try:
        scale = float(scale)
    except (TypeError, ValueError):
        return 1.0
    return round(min(max(scale, SIGNATURE_SCALES[0]), SIGNATURE_SCALES[1]), 2)


def signature_rect(png: bytes, spec: FormSpec, scale: float = 1.0) -> pymupdf.Rect:
    """Real-world size for the (tightly cropped) signature, sitting on the form's signature line."""
    with Image.open(io.BytesIO(png)) as im:
        w, h = im.size
    aspect = w / h
    sh = min(math.sqrt(SIGNATURE_INK_AREA / aspect), SIGNATURE_MAX_H)
    sw = min(sh * aspect, SIGNATURE_MAX_W)
    sh = sw / aspect
    s = clamp_scale(scale)
    sw, sh = sw * s, sh * s
    # never leave the free space above the line
    area, line_y = spec.signature_area, spec.signature_line_y
    k = min(1.0, area.width / sw, (line_y + 3 - area.y0) / sh)
    sw, sh = sw * k, sh * k
    bottom = line_y + min(3, sh * 0.1)  # tails cross the line a little, as with a pen
    x0 = min(max(spec.signature_center_x - sw / 2, area.x0), area.x1 - sw)
    return pymupdf.Rect(x0, bottom - sh, x0 + sw, bottom)


def blank_values(form: dict, spec: FormSpec) -> dict:
    vals = {}
    for f in form["fields"]:
        if f["type"] == "checkbox":
            vals[f["name"]] = f["name"] in spec.default_checked
        elif f["type"] == "combobox":
            vals[f["name"]] = (f["choices"] or [""])[0]
        else:
            vals[f["name"]] = ""
    return vals


def render_background(template: Path, zoom: float = 3.0) -> bytes:
    """The form page without its fields, used as backdrop for the HTML inputs."""
    with pymupdf.open(template) as doc:
        return doc[FORM_PAGE].get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), annots=False).tobytes("png")


def _fit_fontsize(w: pymupdf.Widget, text: str) -> float:
    r = w.rect
    cap = w.text_fontsize or 10
    if not text:
        return min(cap, 9)
    if w.field_flags & _MULTILINE:
        for fs in (9, 8, 7, 6, 5, 4.5, 4):
            if fs > cap:
                continue
            usable = r.width - 4
            lines = sum(max(1, math.ceil(pymupdf.get_text_length(line, "helv", fs) / usable)) for line in text.split("\n"))
            if lines * fs * 1.15 <= r.height - 1:
                return fs
        return 4
    by_height = (r.height - 1.5) * 0.85
    by_width = (r.width - 4) / max(pymupdf.get_text_length(text, "helv", 1), 1e-6)
    return round(max(4, min(cap, by_height, by_width)), 2)


def fill_form(template: Path, spec: FormSpec, values: dict, signature_png: bytes | None,
              signature_scale: float = 1.0) -> pymupdf.Document:
    """Return a one-page document: the filled, signed and flattened form."""
    doc = pymupdf.open(template)
    page = doc[FORM_PAGE]
    for w in page.widgets():
        if w.field_name not in values:
            continue
        v = values[w.field_name]
        if w.field_type == _CHECK:
            # Flip the state directly so the form's own ☒ appearance is kept (update() would redraw a ✓).
            state = f"/{w.on_state()}" if v else "/Off"
            doc.xref_set_key(w.xref, "AS", state)
            doc.xref_set_key(w.xref, "V", state)
            continue
        if w.field_type == _COMBO:
            w.field_value = v if v in (w.choice_values or []) else (w.choice_values or ["-"])[0]
        elif w.field_type == _TEXT:
            text = str(v or "")
            w.text_fontsize = _fit_fontsize(w, text)
            w.field_value = text
            if not text:  # PyMuPDF skips empty values, so the template's own value would stay
                doc.xref_set_key(w.xref, "V", "()")
        else:
            continue
        w.update()
    if signature_png:
        page.insert_image(signature_rect(signature_png, spec, signature_scale), stream=signature_png,
                          keep_proportion=True)
    doc.select([FORM_PAGE])
    doc.bake()  # fields become plain page content: looks identical in every viewer, can't be altered
    return doc


# --------------------------------------------------------------------------- the blank forms


def fields_fingerprint(names) -> str:
    """Tells versions of a form apart: a new version renames, adds or drops fields."""
    return hashlib.sha256("\n".join(sorted(names)).encode()).hexdigest()[:16]


def _field_names(page: pymupdf.Page) -> set:
    return {w.field_name for w in page.widgets() if w.field_type in (_TEXT, _CHECK, _COMBO)}


def fingerprint_of(pdf: Path) -> str:
    """The fields_sha of a form's PDF: to put in its FormSpec when the app is updated for a new version."""
    with pymupdf.open(pdf) as doc:
        return fields_fingerprint(_field_names(doc[FORM_PAGE]))


def is_version(pdf: Path, spec: FormSpec) -> bool:
    """Is this PDF the version of the form that the app is made for?"""
    try:
        return fingerprint_of(pdf) == spec.fields_sha
    except Exception:  # damaged or not a PDF
        return False


def _empty_fields(doc: pymupdf.Document) -> int:
    """Clears what was filled in with a PDF viewer: field values, and notes or drawings on the pages.
    Returns how many there were."""
    n = 0
    for page in doc:
        notes = list(page.annots())  # not the fields: annots() leaves them out
        for a in notes:
            page.delete_annot(a)
        n += len(notes)
        for w in page.widgets():
            if w.field_type == _CHECK and w.field_value not in (False, "Off", "", None):
                doc.xref_set_key(w.xref, "AS", "/Off")
                doc.xref_set_key(w.xref, "V", "/Off")
            elif w.field_type == _TEXT and w.field_value:
                doc.xref_set_key(w.xref, "V", "()")
                doc.xref_set_key(w.xref, "AP", "null")  # its drawn text
            elif w.field_type == _COMBO and w.choice_values and w.field_value != w.choice_values[0]:
                w.field_value = w.choice_values[0]
                w.update()
            else:
                continue
            n += 1
    return n


def _written_on(page: pymupdf.Page, spec: FormSpec) -> bool:
    """Is something written into the page itself, where a blank form has nothing: a signature or text
    that a PDF viewer flattened into the page, which emptying the fields can't remove?"""
    boxes = [w.rect for w in page.widgets() if w.field_type == _TEXT] + [spec.signature_area]
    if any(any(box.contains((pymupdf.Rect(word[:4]).tl + pymupdf.Rect(word[:4]).br) * 0.5) for box in boxes)
           for word in page.get_text("words")):
        return True
    # strokes of a signature; the form's own signature line is flat (no height), so it doesn't count
    if any(spec.signature_area.contains(d["rect"]) and not d["rect"].is_empty for d in page.get_drawings()):
        return True
    return any(spec.signature_area.contains(r) for img in page.get_images() for r in page.get_image_rects(img[0]))


def check_form(data: bytes) -> tuple[str, bytes, int]:
    """For a PDF added as one of the blank forms: (its kind, the blank form, how many filled-in fields
    were emptied). A form already filled in is fine: it is emptied. Raises ValueError, with a message
    for the person, when it isn't the version of a form this app is made for."""
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:
        raise ValueError("This isn't a PDF.") from None
    with doc:
        if doc.needs_pass:
            raise ValueError("This PDF is password-protected.")
        if doc.page_count <= FORM_PAGE:
            raise ValueError("This PDF is empty.")
        page = doc[FORM_PAGE]
        heading = " ".join(page.get_text().split()).lower()
        kind = next((k for k, spec in FORMS.items() if spec.title.lower() in heading), None)
        if kind is None:
            raise ValueError("This isn't one of the two forms: the English travel request "
                             "or reimbursement form.")
        spec = FORMS[kind]
        names = _field_names(page)
        if not names:
            raise ValueError(f"This copy of “{spec.title}” has no fields to fill in (printed, scanned or "
                             f"made by this app). Download the fillable form from MAX: {spec.download_name}")
        if fields_fingerprint(names) != spec.fields_sha:
            raise ValueError(f"This is another version of “{spec.title}” than the one this app is made for "
                             f"({spec.download_name}). If MAX now has a new version, tell the app's maintainer.")
        emptied = _empty_fields(doc)
        if _written_on(page, spec):
            raise ValueError(f"In this copy of “{spec.title}”, a signature or text was written into the page "
                             f"itself, which can't be removed. Download the blank form from MAX: "
                             f"{spec.download_name}")
        if not emptied:
            return kind, data, 0
        return kind, doc.tobytes(garbage=4, deflate=True), emptied


# --------------------------------------------------------------------------- signature


def clean_signature(data: bytes) -> bytes:
    """Make a light background transparent and crop to the ink. Works for scans and drawings."""
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGBA")
    flat = Image.alpha_composite(Image.new("RGBA", img.size, "white"), img).convert("L")
    # darkness -> opacity: paper (>225) vanishes, ink (<140) stays fully opaque
    ink = flat.point(lambda v: 0 if v > 225 else 255 if v < 140 else int((225 - v) * 3))
    alpha = ImageChops.darker(img.getchannel("A"), ink)
    bbox = _despeckle(alpha)  # dust on a scan/photo would otherwise defeat the crop
    img.putalpha(alpha)
    if not bbox:
        raise ValueError("The signature image looks empty.")
    pad = 6
    bbox = (max(bbox[0] - pad, 0), max(bbox[1] - pad, 0), min(bbox[2] + pad, img.width), min(bbox[3] + pad, img.height))
    img = img.crop(bbox)
    img.thumbnail((1400, 600))
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


def _despeckle(alpha: Image.Image) -> tuple | None:
    """Erase isolated specks from `alpha` (in place) and return the bounding box of the real ink.

    Works on a ~300 px copy: connected blobs holding < 0.3 % of the ink are dust, not signature
    (an i-dot or accent is still well above that).
    """
    f = max(1, math.ceil(max(alpha.size) / 300))
    mask = alpha.point(lambda a: 255 if a > 64 else 0).reduce(f).point(lambda a: 255 if a else 0)
    w, h = mask.size
    data, seen, blobs = mask.tobytes(), bytearray(w * h), []
    for start in range(w * h):
        if not data[start] or seen[start]:
            continue
        seen[start], stack, blob = 1, [start], []
        while stack:
            i = stack.pop()
            blob.append(i)
            x, y = i % w, i // w
            for yy in (y - 1, y, y + 1):
                if 0 <= yy < h:
                    for xx in (x - 1, x, x + 1):
                        j = yy * w + xx
                        if 0 <= xx < w and data[j] and not seen[j]:
                            seen[j] = 1
                            stack.append(j)
        blobs.append(blob)
    if not blobs:
        return None
    total = sum(map(len, blobs))
    keep = [b for b in blobs if len(b) >= max(3, 0.003 * total)] or [max(blobs, key=len)]
    kept = {id(b) for b in keep}
    eraser = ImageDraw.Draw(alpha)
    for blob in blobs:
        if id(blob) not in kept:
            for i in blob:
                x, y = i % w * f, i // w * f
                eraser.rectangle((x, y, x + f - 1, y + f - 1), fill=0)
    xs = [i % w for b in keep for i in b]
    ys = [i // w for b in keep for i in b]
    region = (min(xs) * f, min(ys) * f, min((max(xs) + 1) * f, alpha.width), min((max(ys) + 1) * f, alpha.height))
    inner = alpha.crop(region).point(lambda a: 255 if a > 24 else 0).getbbox()
    if not inner:
        return None
    return (region[0] + inner[0], region[1] + inner[1], region[0] + inner[2], region[1] + inner[3])


# --------------------------------------------------------------------------- attachments


def sniff(data: bytes) -> str:
    """'pdf' or 'image'; raises ValueError for anything we can't embed."""
    if data[:1024].lstrip().startswith(b"%PDF") or b"%PDF-" in data[:1024]:
        try:
            with pymupdf.open(stream=data, filetype="pdf") as doc:
                if doc.needs_pass and not doc.authenticate(""):
                    raise ValueError("This PDF is password protected.")
                if doc.page_count == 0:
                    raise ValueError("This PDF has no pages.")
        except RuntimeError as e:
            raise ValueError(f"Could not read this PDF ({e}).") from e
        return "pdf"
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.verify()
    except Exception as e:
        raise ValueError("Not a PDF or an image format I can read (JPEG, PNG, HEIC, WebP, TIFF…).") from e
    return "image"


def pdf_page_count(data: bytes) -> int:
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        return doc.page_count


def _load_image(data: bytes, rotation: int) -> Image.Image:
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
    if img.mode in ("RGBA", "LA", "P", "PA"):
        img = img.convert("RGBA")
        img = Image.alpha_composite(Image.new("RGBA", img.size, "white"), img)
    img = img.convert("RGB")
    if rotation % 360:
        img = img.rotate(-rotation, expand=True)  # clockwise
    return img


def _encode_for_pdf(img: Image.Image, src_format: str | None) -> bytes:
    img = img.copy()
    img.thumbnail((IMAGE_MAX_PX, IMAGE_MAX_PX))
    out = io.BytesIO()
    if src_format in ("PNG", "GIF", "BMP"):  # screenshots: keep text crisp
        img.save(out, "PNG", optimize=True)
    else:
        img.save(out, "JPEG", quality=85, optimize=True)
    return out.getvalue()


def _add_image_page(doc: pymupdf.Document, data: bytes, rotation: int, caption: str) -> None:
    with Image.open(io.BytesIO(data)) as probe:
        fmt = probe.format
    img = _load_image(data, rotation)
    a4 = pymupdf.paper_rect("a4")
    if img.width > img.height:
        a4 = pymupdf.Rect(0, 0, a4.height, a4.width)
    page = doc.new_page(width=a4.width, height=a4.height)
    top = PAGE_MARGIN
    if caption:  # htmlbox: full Unicode (€, →, ł…) via MuPDF's fallback fonts
        page.insert_htmlbox(
            pymupdf.Rect(PAGE_MARGIN, PAGE_MARGIN - 6, a4.width - PAGE_MARGIN, PAGE_MARGIN + 14),
            f'<p style="font-family:sans-serif;font-size:10pt;color:#404040;margin:0">{html.escape(caption)}</p>',
        )
        top += 18
    area = pymupdf.Rect(PAGE_MARGIN, top, a4.width - PAGE_MARGIN, a4.height - PAGE_MARGIN)
    page.insert_image(area, stream=_encode_for_pdf(img, fmt), keep_proportion=True)


def _add_pdf(doc: pymupdf.Document, data: bytes, rotation: int) -> None:
    with pymupdf.open(stream=data, filetype="pdf") as src:
        if src.needs_pass:
            src.authenticate("")
        start = doc.page_count
        doc.insert_pdf(src)
    if rotation % 360:
        for i in range(start, doc.page_count):
            p = doc[i]
            p.set_rotation((p.rotation + rotation) % 360)


def thumbnail(data: bytes, kind: str, rotation: int, width: int = 320) -> bytes:
    if kind == "pdf":
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass:
                doc.authenticate("")
            page = doc[0]
            page.set_rotation((page.rotation + rotation) % 360)
            zoom = width / page.rect.width
            return page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("png")
    img = _load_image(data, rotation)
    img.thumbnail((width, width * 2))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=80)
    return out.getvalue()


# --------------------------------------------------------------------------- compile


def build(template: Path, spec: FormSpec, values: dict, signature_png: bytes | None, attachments: list[dict],
          out_path: Path, signature_scale: float = 1.0) -> dict:
    """attachments: [{"data": bytes, "kind": "pdf"|"image", "rotation": int, "caption": str, "name": str}]"""
    values = dict(values)
    place_date = spec.place_date_field
    values[place_date] = place_and_date(place_from(values.get(place_date, "")))

    doc = fill_form(template, spec, values, signature_png, signature_scale)
    toc = [[1, spec.title, 1]]
    for i, att in enumerate(attachments, 1):
        label = att.get("caption") or Path(att.get("name", "")).stem or f"Receipt {i}"
        start = doc.page_count + 1
        if att["kind"] == "pdf":
            _add_pdf(doc, att["data"], att.get("rotation", 0))
        else:
            _add_image_page(doc, att["data"], att.get("rotation", 0), f"{i}. {label}" if att.get("caption") else "")
        toc.append([1, f"{i}. {label}", start])
    doc.set_toc(toc)

    name = values.get("Name, Vorname", "").strip()
    doc.set_metadata({
        "title": " – ".join(x for x in (spec.title, name, one_line(values.get("Reiseziel"))) if x),
        "author": name,
        "creator": "easy_MPI_form",
        "producer": f"PyMuPDF {pymupdf.VersionBind}",
    })
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".part.pdf")
    doc.save(tmp, garbage=4, deflate=True, deflate_images=True)
    pages = doc.page_count
    doc.close()
    tmp.replace(out_path)
    return {"path": str(out_path), "pages": pages, "bytes": out_path.stat().st_size, "date": values[place_date]}


# --------------------------------------------------------------------------- read back


def made_by_app(pdf: Path) -> str | None:
    """'request' or 'claim' for a PDF that build() made (its title starts with the form's title), else None."""
    with pymupdf.open(pdf) as doc:
        meta = doc.metadata or {}
    if meta.get("creator") != "easy_MPI_form":
        return None
    return next((kind for kind, spec in FORMS.items() if (meta.get("title") or "").startswith(spec.title)), None)


def read_fields(pdf: Path) -> dict:
    """The values of a form filled in a PDF viewer (its fields are still there); {} if it has none."""
    values = {}
    with pymupdf.open(pdf) as doc:
        for w in doc[FORM_PAGE].widgets():
            if w.field_type == _CHECK:
                values[w.field_name] = w.field_value not in ("", "Off", False, None)
            elif w.field_type in (_TEXT, _COMBO):
                values[w.field_name] = w.field_value or ""
    return values


def read_back(pdf: Path, template: Path) -> tuple[dict, list[dict]]:
    """Recover the form values and the receipts from a PDF that build() made.

    Field text is what the filled fields drew (Helvetica; the form's own labels are Roboto), a box
    counts as ticked when its inside is dark, and the receipts are split at the bookmarks.
    Returns (values, [{"name", "data": PDF bytes, "pages"}]).
    """
    with pymupdf.open(pdf) as doc:
        page = doc[FORM_PAGE]
        drawn = []  # (rect, text) of each line the fields drew
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                spans = [s for s in line["spans"] if s["font"].startswith("Helvetica")]
                text = "".join(s["text"] for s in spans).strip()
                if text:
                    r = pymupdf.Rect(spans[0]["bbox"])
                    for s in spans[1:]:
                        r |= s["bbox"]
                    drawn.append((r, text))

        values = {}
        with pymupdf.open(template) as tpl:
            for w in tpl[FORM_PAGE].widgets():
                box = w.rect
                if w.field_type == _CHECK:
                    pix = page.get_pixmap(clip=box + (1.5, 1.5, -1.5, -1.5), matrix=pymupdf.Matrix(4, 4),
                                          colorspace=pymupdf.csGRAY)
                    values[w.field_name] = sum(v < 128 for v in pix.samples) > 0.1 * pix.width * pix.height
                elif w.field_type in (_TEXT, _COMBO):
                    inside = sorted((r for r in drawn if (r[0].tl + r[0].br) / 2 in box), key=lambda r: (r[0].y0, r[0].x0))
                    text = ("\n" if w.field_flags & _MULTILINE else " ").join(t for _, t in inside)
                    if w.field_type == _COMBO:
                        choices = list(w.choice_values or [])
                        text = text if text in choices else (choices or [""])[0]
                    values[w.field_name] = text

        starts = [(title, start) for level, title, start, *_ in doc.get_toc() if level == 1 and start > 1]
        if not starts and doc.page_count > 1:
            starts = [("Receipts", 2)]
        receipts = []
        for i, (title, start) in enumerate(starts):
            end = starts[i + 1][1] - 1 if i + 1 < len(starts) else doc.page_count
            with pymupdf.open() as part:
                part.insert_pdf(doc, from_page=start - 1, to_page=end - 1)
                label = re.sub(r"^\d+\.\s*", "", title).strip().replace("/", "-") or f"Receipt {i + 1}"
                receipts.append({"name": f"{label}.pdf", "data": part.tobytes(garbage=3, deflate=True),
                                 "pages": part.page_count})
    return values, receipts
