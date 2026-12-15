#!/usr/bin/env python3
"""Travel-expense claim builder: fill + sign the MPI form, add receipts, get one PDF.

Run:  ./run.sh            (or: .venv/bin/python app.py [--template FORM.pdf] [--port 8765])
      ./run.sh --import output/*.pdf   (add PDFs made by this app to the history)
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import html
import io
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import uuid
import webbrowser
from pathlib import Path

from flask import Flask, abort, jsonify, redirect, request, send_file, send_from_directory

import formpdf as F

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"  # profile + saved signature (kept between claims) + every claim
CLAIMS = DATA / "claims"  # one folder per claim, see Claim
ACTIVE = DATA / "active_claim.txt"  # id of the claim the app shows
LEGACY_WORK = DATA / "current"  # where earlier versions kept their single claim
OUTPUT = ROOT / "output"
PROFILE = DATA / "profile.json"
SIGNATURE = DATA / "signature.png"
KEY_FILE = DATA / "key"  # secret in the link the app opens; the browser then keeps it in a cookie
OPENER = DATA / "open.html"  # Linux: the browser is given this file, which redirects to the link
# 127.0.0.1 cookies are shared by all ports, so each install gets its own cookie name
COOKIE = "easy_mpi_form_" + hashlib.sha256(str(ROOT).encode()).hexdigest()[:8]
CLIENT_HEADER = ("X-Requested-With", "easy-mpi-form")
CLAIM_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{4}")  # creation time + random suffix

app = Flask(__name__, static_folder=str(ROOT / "static"), static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 80 * 1024 * 1024
TEMPLATE: Path = ROOT / "2024_Reisekostenabrechnung-englisch.pdf"
KEY = ""  # set in main()
_form_cache: dict = {}
_lock = threading.Lock()


# --------------------------------------------------------------------------- storage helpers


def make_private(folder: Path) -> None:
    """Only the owner may enter it: on a shared computer, other users can't read claims or PDFs."""
    folder.mkdir(parents=True, exist_ok=True)
    try:
        folder.chmod(0o700)
    except OSError as e:  # e.g. a network drive without Unix permissions
        print(f"  ! Could not make {folder} private: {e}", file=sys.stderr)


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def load_key() -> str:
    """The secret kept between runs, so open tabs and the browser's cookie stay valid after a restart."""
    try:
        key = KEY_FILE.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        key = ""
    if len(key) < 32:
        key = secrets.token_urlsafe(32)
        _write_private(KEY_FILE, key)
    return key


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def form() -> dict:
    if not _form_cache:
        _form_cache.update(F.describe_form(TEMPLATE))
    return _form_cache


# --------------------------------------------------------------------------- claims


class Claim:
    """One claim = one folder: draft.json (form values), manifest.json + receipts/ (the receipts in
    order), build.json (where its PDF was last written). Claims are edited in place."""

    def __init__(self, cid: str):
        self.id = cid
        self.dir = CLAIMS / cid
        self.draft = self.dir / "draft.json"
        self.manifest = self.dir / "manifest.json"
        self.receipts = self.dir / "receipts"
        self.build = self.dir / "build.json"

    @staticmethod
    def new(created: dt.datetime | None = None) -> "Claim":
        return Claim(f"{created or dt.datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}")

    def values(self) -> dict | None:
        return _read_json(self.draft, None)

    def items(self) -> list[dict]:
        return _read_json(self.manifest, [])

    def save_items(self, items: list[dict]) -> None:
        _write_json(self.manifest, items)

    def last_build(self) -> dict | None:
        b = _read_json(self.build, None)
        return b if b and Path(b.get("path", "")).exists() else None

    def has_content(self) -> bool:
        """Anything beyond what a new claim starts with (profile fields, place and date)?"""
        if self.items() or self.build.exists():
            return True
        blank = F.blank_values(form())
        skip = {*F.PERSONAL_FIELDS, F.PLACE_DATE_FIELD}
        return any(v != blank.get(k) for k, v in (self.values() or {}).items() if k not in skip)


def all_claims() -> list[Claim]:
    if not CLAIMS.is_dir():
        return []
    return sorted((Claim(p.name) for p in CLAIMS.iterdir() if p.is_dir() and CLAIM_ID.fullmatch(p.name)),
                  key=lambda c: c.id, reverse=True)  # newest first


def set_active(claim: Claim) -> None:
    ACTIVE.parent.mkdir(parents=True, exist_ok=True)
    ACTIVE.write_text(claim.id, encoding="utf-8")


def active() -> Claim:
    try:
        cid = ACTIVE.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        cid = ""
    if not CLAIM_ID.fullmatch(cid):
        claim = Claim.new()
        set_active(claim)
        return claim
    return Claim(cid)


def current() -> Claim:
    """The claim a request is about: the one named in it (the page sends the claim it shows, so a
    late autosave can't land in another claim), else the active one."""
    cid = request.args.get("claim") or request.headers.get("X-Claim") or ""
    return Claim(cid) if CLAIM_ID.fullmatch(cid) else active()


def existing(cid: str) -> Claim:
    if not CLAIM_ID.fullmatch(cid) or not (CLAIMS / cid).is_dir():
        abort(404)
    return Claim(cid)


def switch_to(target: Claim) -> None:
    """Show another claim; the one we leave is dropped only if nothing was entered in it."""
    old = active()
    if old.id != target.id and not old.has_content():
        shutil.rmtree(old.dir, ignore_errors=True)
    set_active(target)


def summary(c: Claim, active_id: str) -> dict:
    v = c.values() or {}
    b = c.last_build()
    dates = [d for i in range(1, 6) if (d := str(v.get(f"{i} - Datum", "")).strip())]
    stamps = [p.stat().st_mtime for p in (c.draft, c.manifest) if p.exists()]
    edited = max(stamps, default=c.dir.stat().st_mtime)
    return {
        "id": c.id,
        "active": c.id == active_id,
        "destination": str(v.get("Reiseziel", "")).strip(),
        "purpose": str(v.get("Reisezweck", "")).strip(),
        "dates": " – ".join(dict.fromkeys((dates[0], dates[-1]))) if dates else "",
        "receipts": len(c.items()),
        "edited": dt.datetime.fromtimestamp(edited).isoformat(timespec="minutes"),
        "pdf": b and {"name": Path(b["path"]).name, "built": b.get("built", ""),
                      "changedSince": edited > c.build.stat().st_mtime},
    }


def find(claim: Claim, att_id: str) -> dict:
    for item in claim.items():
        if item["id"] == att_id:
            return item
    abort(404)


def initial_values(claim: Claim) -> dict:
    """The claim's draft if it has one; else the template (first run) or a clean form + profile."""
    fm = form()
    draft = claim.values()
    profile = _read_json(PROFILE, None)
    if draft is not None:
        values = {**F.blank_values(fm), **draft}
    elif not (profile or {}).get("fields"):  # first run: start from what's in the template PDF
        values = dict(fm["templateValues"])
    else:
        values = {**F.blank_values(fm), **profile.get("fields", {})}
    place = F.place_from(values.get(F.PLACE_DATE_FIELD, "")) or (profile or {}).get("place", "")
    values[F.PLACE_DATE_FIELD] = F.place_and_date(place)
    return values


def default_filename(values: dict, claim: Claim) -> str:
    b = claim.last_build()
    if b:  # creating the PDF of an earlier claim again replaces its PDF
        p = Path(b["path"])
        return p.name if p.parent == OUTPUT else str(p)
    dest = re.sub(r"[^\w-]+", "_", values.get("Reiseziel", "").strip(), flags=re.UNICODE).strip("_")
    return f"Reisekosten_{dt.date.today().isoformat()}{'_' + dest if dest else ''}.pdf"


def resolve_output(name: str) -> Path:
    name = (name or "").strip() or "Reisekosten.pdf"
    p = Path(name).expanduser()
    if not p.is_absolute():
        p = OUTPUT / p
    if p.suffix.lower() != ".pdf":
        p = p.with_name(p.name + ".pdf")
    return p


def public(item: dict) -> dict:
    return {k: item[k] for k in ("id", "name", "kind", "caption", "rotation", "pages")}


# --------------------------------------------------------------------------- request guard


LOCKED_PAGE = """<!doctype html><meta charset="utf-8"><title>Travel expense claim</title>
<p style="font:16px/1.5 sans-serif;max-width:34em;margin:4em auto">This page needs its key.
Open the link printed in the terminal where <code>./run.sh</code> is running
(it ends in <code>?key=…</code>).</p>"""


def _is_key(value: str | None) -> bool:
    return bool(value) and hmac.compare_digest(value.encode(), KEY.encode())


@app.before_request
def guard():
    # Only answer to localhost (blocks DNS rebinding).
    host = (request.host or "").rsplit(":", 1)[0]
    if host not in ("127.0.0.1", "localhost"):
        abort(403)
    # Only answer to the browser holding the key: 127.0.0.1 is open to every user of this computer.
    if request.path == "/" and "key" in request.args:  # the link the app opened
        if not _is_key(request.args["key"]):
            return LOCKED_PAGE, 403
        resp = redirect("/", 303)  # takes the key out of the address bar
        resp.set_cookie(COOKIE, KEY, max_age=365 * 24 * 3600, httponly=True, samesite="Lax")
        return resp
    if not _is_key(request.cookies.get(COOKIE)):
        if request.path.startswith("/api/"):
            return jsonify(error="No key: reopen the app with the link printed in the terminal."), 403
        return LOCKED_PAGE, 403
    # Require our header on writes (blocks CSRF).
    if request.method not in ("GET", "HEAD") and request.headers.get(CLIENT_HEADER[0]) != CLIENT_HEADER[1]:
        abort(403)


# --------------------------------------------------------------------------- routes: page + form


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


def state() -> dict:
    claim = active()
    values = initial_values(claim)
    fm = form()
    return dict(
        claimId=claim.id,
        lastBuild=claim.last_build(),
        fields=fm["fields"],
        pageWidthPt=fm["pageWidthPt"],
        pageHeightPt=fm["pageHeightPt"],
        signatureBox=fm["signatureBox"],
        exclusivePairs=F.EXCLUSIVE_PAIRS,
        placeDateField=F.PLACE_DATE_FIELD,
        values=values,
        **signature_info(),
        attachments=[public(i) for i in claim.items()],
        defaultFilename=default_filename(values, claim),
        outputDir=str(OUTPUT),
        template=TEMPLATE.name,
    )


@app.get("/api/state")
def get_state():
    return jsonify(state())


@app.get("/api/form.png")
def form_png():
    if "png" not in _form_cache:
        form()
        _form_cache["png"] = F.render_background(TEMPLATE)
    return send_file(io.BytesIO(_form_cache["png"]), mimetype="image/png", max_age=3600)


@app.post("/api/draft")
def save_draft():
    claim = current()
    values = request.get_json(force=True).get("values", {})
    _write_json(claim.draft, values)
    return jsonify(ok=True, defaultFilename=default_filename(values, claim))


# --------------------------------------------------------------------------- routes: history


@app.post("/api/claims/new")
def new_claim():
    with _lock:
        switch_to(Claim.new())
    return jsonify(state())


@app.get("/api/claims")
def list_claims():
    active_id = active().id
    return jsonify(claims=[summary(c, active_id) for c in all_claims() if c.has_content()])


@app.post("/api/claims/<cid>/open")
def open_claim(cid):
    claim = existing(cid)
    with _lock:
        switch_to(claim)
    return jsonify(state())


@app.delete("/api/claims/<cid>")
def delete_claim(cid):
    claim = existing(cid)
    with _lock:
        if claim.id == active().id:
            set_active(Claim.new())
        shutil.rmtree(claim.dir, ignore_errors=True)
    return jsonify(ok=True)


# --------------------------------------------------------------------------- routes: signature


def update_profile(**changes) -> dict:
    profile = {**_read_json(PROFILE, {}), **changes}
    _write_json(PROFILE, profile)
    return profile


def signature_scale() -> float:
    return F.clamp_scale(_read_json(PROFILE, {}).get("signatureScale", 1.0))


def signature_info() -> dict:
    """Whether we have a signature, and where exactly it lands on the page (in %)."""
    scale = signature_scale()
    if not SIGNATURE.exists():
        return {"hasSignature": False, "signaturePlacement": None, "signatureScale": scale}
    fm = form()
    page = F.pymupdf.Rect(0, 0, fm["pageWidthPt"], fm["pageHeightPt"])
    rect = F.signature_rect(SIGNATURE.read_bytes(), scale)
    return {"hasSignature": True, "signaturePlacement": F.rect_pct(rect, page), "signatureScale": scale}


@app.post("/api/signature/scale")
def set_signature_scale():
    update_profile(signatureScale=F.clamp_scale(request.get_json(force=True).get("scale")))
    return jsonify(signature_info())


@app.get("/api/signature.png")
def get_signature():
    if not SIGNATURE.exists():
        abort(404)
    return send_file(SIGNATURE, mimetype="image/png", max_age=0)


@app.post("/api/signature")
def put_signature():
    try:
        png = F.clean_signature(request.get_data())
    except Exception as e:
        return jsonify(error=f"Could not use this image: {e}"), 400
    if request.args.get("dry"):  # preview only
        return send_file(io.BytesIO(png), mimetype="image/png")
    DATA.mkdir(parents=True, exist_ok=True)
    SIGNATURE.write_bytes(png)
    return jsonify(signature_info())


@app.delete("/api/signature")
def delete_signature():
    SIGNATURE.unlink(missing_ok=True)
    return jsonify(signature_info())


# --------------------------------------------------------------------------- routes: receipts


@app.post("/api/attachments")
def add_attachment():
    f = request.files.get("file")
    if not f:
        return jsonify(error="No file received."), 400
    data = f.read()
    try:
        kind = F.sniff(data)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    claim = current()
    att_id = uuid.uuid4().hex[:12]
    name = Path(f.filename or "receipt").name
    claim.receipts.mkdir(parents=True, exist_ok=True)
    (claim.receipts / att_id).write_bytes(data)
    item = {
        "id": att_id,
        "name": name,
        "kind": kind,
        "caption": request.form.get("caption", ""),
        "rotation": 0,
        "pages": F.pdf_page_count(data) if kind == "pdf" else 1,
    }
    with _lock:
        claim.save_items(claim.items() + [item])
    return jsonify(public(item))


@app.patch("/api/attachments/<att_id>")
def edit_attachment(att_id):
    body = request.get_json(force=True)
    claim = current()
    with _lock:
        items = claim.items()
        for item in items:
            if item["id"] == att_id:
                if "caption" in body:
                    item["caption"] = str(body["caption"])[:200]
                if "rotation" in body:
                    item["rotation"] = int(body["rotation"]) % 360
                claim.save_items(items)
                return jsonify(public(item))
    abort(404)


@app.delete("/api/attachments/<att_id>")
def delete_attachment(att_id):
    claim = current()
    with _lock:
        claim.save_items([i for i in claim.items() if i["id"] != att_id])
        (claim.receipts / att_id).unlink(missing_ok=True)
    return jsonify(ok=True)


@app.post("/api/attachments/order")
def reorder():
    ids = request.get_json(force=True).get("ids", [])
    claim = current()
    with _lock:
        by_id = {i["id"]: i for i in claim.items()}
        ordered = [by_id.pop(i) for i in ids if i in by_id] + list(by_id.values())
        claim.save_items(ordered)
    return jsonify(ok=True)


@app.get("/api/attachments/<att_id>/thumb")
def attachment_thumb(att_id):
    claim = current()
    item = find(claim, att_id)
    data = (claim.receipts / att_id).read_bytes()
    img = F.thumbnail(data, item["kind"], item["rotation"])
    mime = "image/png" if img[:4] == b"\x89PNG" else "image/jpeg"
    return send_file(io.BytesIO(img), mimetype=mime, max_age=0)


# --------------------------------------------------------------------------- routes: build


@app.post("/api/build")
def build():
    body = request.get_json(force=True)
    claim = current()
    values = body.get("values", {})
    out = resolve_output(body.get("filename", ""))
    attachments = [{**i, "data": (claim.receipts / i["id"]).read_bytes()} for i in claim.items()]
    signature = SIGNATURE.read_bytes() if SIGNATURE.exists() else None
    try:
        result = F.build(TEMPLATE, values, signature, attachments, out, signature_scale())
    except Exception as e:  # surface the reason in the UI instead of a bare 500
        app.logger.exception("build failed")
        return jsonify(error=f"Building the PDF failed: {e}"), 500
    _write_json(claim.draft, values)
    update_profile(
        place=F.place_from(values.get(F.PLACE_DATE_FIELD, "")),
        fields={k: values.get(k, "") for k in F.PERSONAL_FIELDS},
    )
    _write_json(claim.build, {**result, "built": dt.datetime.now().isoformat(timespec="seconds")})  # last
    return jsonify(result)


def _last_output() -> Path:
    b = current().last_build()
    if not b:
        abort(404)
    return Path(b["path"])


@app.get("/api/output.pdf")
def output_pdf():
    return send_file(_last_output(), mimetype="application/pdf", max_age=0)


@app.post("/api/open")
def open_output():
    p = _last_output()
    target = p.parent if request.get_json(force=True).get("what") == "folder" else p
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    try:
        subprocess.Popen([opener, str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        return jsonify(error=f"'{opener}' not found; the file is at {p}"), 500
    return jsonify(ok=True)


# --------------------------------------------------------------------------- legacy data + import


def _built_at(path: Path) -> str:
    return dt.datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")


def migrate_legacy() -> None:
    """Earlier versions kept one claim in data/current/: make it a claim of the history."""
    if not LEGACY_WORK.is_dir():
        return
    stamp = max((p.stat().st_mtime for p in LEGACY_WORK.rglob("*")), default=LEGACY_WORK.stat().st_mtime)
    claim = Claim.new(dt.datetime.fromtimestamp(stamp))
    CLAIMS.mkdir(parents=True, exist_ok=True)
    LEGACY_WORK.rename(claim.dir)
    last = claim.dir / "last_output.txt"
    if last.exists():
        pdf = Path(last.read_text(encoding="utf-8").strip())
        if pdf.is_file():
            _write_json(claim.build, {"path": str(pdf), "bytes": pdf.stat().st_size, "built": _built_at(pdf)})
        last.unlink()
    set_active(claim)


def import_pdfs(paths: list[Path]) -> None:
    """Rebuild claims (form values + receipts) from PDFs this app made, e.g. from before the history."""
    known = {b["path"] for c in all_claims() if (b := _read_json(c.build, None))}
    for pdf in paths:
        pdf = pdf.expanduser().resolve()
        if str(pdf) in known:
            print(f"  = {pdf.name}: already in the history")
            continue
        try:
            values, receipts = F.read_back(pdf, TEMPLATE)
        except Exception as e:
            print(f"  ✗ {pdf.name}: {e}")
            continue
        claim = Claim.new(dt.datetime.fromtimestamp(pdf.stat().st_mtime))
        claim.receipts.mkdir(parents=True)
        items = []
        for r in receipts:
            att_id = uuid.uuid4().hex[:12]
            (claim.receipts / att_id).write_bytes(r["data"])
            items.append({"id": att_id, "name": r["name"], "kind": "pdf", "caption": "", "rotation": 0,
                          "pages": r["pages"]})
        claim.save_items(items)
        _write_json(claim.draft, values)
        _write_json(claim.build, {"path": str(pdf), "pages": F.pdf_page_count(pdf.read_bytes()),
                                  "bytes": pdf.stat().st_size, "date": values.get(F.PLACE_DATE_FIELD, ""),
                                  "built": _built_at(pdf)})
        known.add(str(pdf))
        print(f"  ✓ {pdf.name}: {values.get('Reiseziel') or '(no destination)'}, {len(items)} receipt(s)")


# --------------------------------------------------------------------------- main


def _free_port(preferred: int) -> int:
    for port in (preferred, 0):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("no free port")


def open_browser(url: str) -> None:
    """On Linux, a browser started as `xdg-open URL` shows the URL, key included, to every user of the
    computer (ps). So the browser gets a private file that redirects to it. macOS passes the URL
    through osascript's input, out of sight."""
    if sys.platform == "darwin":
        webbrowser.open(url)
        return
    link = html.escape(url)
    _write_private(OPENER, f'<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url={link}">'
                           f'<title>Travel expense claim</title><p><a href="{link}">Open the travel expense claim</a></p>')
    webbrowser.open(OPENER.as_uri())


def main() -> None:
    global TEMPLATE, KEY
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--template", type=Path, default=TEMPLATE, help="the fillable MPI travel-expense form")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="don't open a browser tab")
    ap.add_argument("--import", dest="import_pdfs", nargs="+", type=Path, metavar="PDF",
                    help="add PDFs made by this app to the history (form and receipts are read back), then exit")
    args = ap.parse_args()
    TEMPLATE = args.template.expanduser().resolve()
    if not TEMPLATE.exists():
        sys.exit(f"Form template not found: {TEMPLATE}")
    make_private(DATA)
    make_private(OUTPUT)
    migrate_legacy()
    if args.import_pdfs:
        import_pdfs(args.import_pdfs)
        return
    KEY = load_key()
    port = _free_port(args.port)
    url = f"http://127.0.0.1:{port}/?key={KEY}"
    print(f"\n  Travel expense claim → {url}\n  (this link holds your private key: don't share it; Ctrl+C to quit)\n",
          flush=True)
    if not args.no_browser:
        threading.Timer(0.8, open_browser, args=(url,)).start()
    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
