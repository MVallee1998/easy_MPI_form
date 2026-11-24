#!/usr/bin/env python3
"""Travel-expense claim builder: fill + sign the MPI form, add receipts, get one PDF.

Run:  ./run.sh            (or: .venv/bin/python app.py [--template FORM.pdf] [--port 8765])
"""

from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import re
import shutil
import socket
import subprocess
import sys
import threading
import uuid
import webbrowser
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file, send_from_directory

import formpdf as F

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"  # profile + saved signature (kept between claims)
WORK = DATA / "current"  # the claim in progress (draft values + uploaded receipts)
UPLOADS = WORK / "receipts"
OUTPUT = ROOT / "output"
PROFILE = DATA / "profile.json"
SIGNATURE = DATA / "signature.png"
DRAFT = WORK / "draft.json"
MANIFEST = WORK / "manifest.json"
LAST_OUTPUT = WORK / "last_output.txt"
CLIENT_HEADER = ("X-Requested-With", "easy-mpi-form")

app = Flask(__name__, static_folder=str(ROOT / "static"), static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 80 * 1024 * 1024
TEMPLATE: Path = ROOT / "2024_Reisekostenabrechnung-englisch.pdf"
_form_cache: dict = {}
_lock = threading.Lock()


# --------------------------------------------------------------------------- storage helpers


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


def manifest() -> list[dict]:
    return _read_json(MANIFEST, [])


def save_manifest(items: list[dict]) -> None:
    _write_json(MANIFEST, items)


def find(att_id: str) -> dict:
    for item in manifest():
        if item["id"] == att_id:
            return item
    abort(404)


def initial_values() -> dict:
    """Draft if a claim is in progress; else the template (first run) or a clean form + profile."""
    fm = form()
    draft = _read_json(DRAFT, None)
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


def default_filename(values: dict) -> str:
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


@app.before_request
def guard():
    # Only answer to localhost (blocks DNS rebinding) and require our header on writes (blocks CSRF).
    host = (request.host or "").rsplit(":", 1)[0]
    if host not in ("127.0.0.1", "localhost"):
        abort(403)
    if request.method not in ("GET", "HEAD") and request.headers.get(CLIENT_HEADER[0]) != CLIENT_HEADER[1]:
        abort(403)


# --------------------------------------------------------------------------- routes: page + form


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/state")
def state():
    values = initial_values()
    fm = form()
    return jsonify(
        fields=fm["fields"],
        pageWidthPt=fm["pageWidthPt"],
        pageHeightPt=fm["pageHeightPt"],
        signatureBox=fm["signatureBox"],
        exclusivePairs=F.EXCLUSIVE_PAIRS,
        placeDateField=F.PLACE_DATE_FIELD,
        values=values,
        **signature_info(),
        attachments=[public(i) for i in manifest()],
        defaultFilename=default_filename(values),
        outputDir=str(OUTPUT),
        template=TEMPLATE.name,
    )


@app.get("/api/form.png")
def form_png():
    if "png" not in _form_cache:
        form()
        _form_cache["png"] = F.render_background(TEMPLATE)
    return send_file(io.BytesIO(_form_cache["png"]), mimetype="image/png", max_age=3600)


@app.post("/api/draft")
def save_draft():
    values = request.get_json(force=True).get("values", {})
    _write_json(DRAFT, values)
    return jsonify(ok=True, defaultFilename=default_filename(values))


@app.post("/api/reset")
def reset():
    with _lock:
        shutil.rmtree(WORK, ignore_errors=True)
    return state()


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
    att_id = uuid.uuid4().hex[:12]
    name = Path(f.filename or "receipt").name
    UPLOADS.mkdir(parents=True, exist_ok=True)
    (UPLOADS / att_id).write_bytes(data)
    item = {
        "id": att_id,
        "name": name,
        "kind": kind,
        "caption": request.form.get("caption", ""),
        "rotation": 0,
        "pages": F.pdf_page_count(data) if kind == "pdf" else 1,
    }
    with _lock:
        save_manifest(manifest() + [item])
    return jsonify(public(item))


@app.patch("/api/attachments/<att_id>")
def edit_attachment(att_id):
    body = request.get_json(force=True)
    with _lock:
        items = manifest()
        for item in items:
            if item["id"] == att_id:
                if "caption" in body:
                    item["caption"] = str(body["caption"])[:200]
                if "rotation" in body:
                    item["rotation"] = int(body["rotation"]) % 360
                save_manifest(items)
                return jsonify(public(item))
    abort(404)


@app.delete("/api/attachments/<att_id>")
def delete_attachment(att_id):
    with _lock:
        save_manifest([i for i in manifest() if i["id"] != att_id])
        (UPLOADS / att_id).unlink(missing_ok=True)
    return jsonify(ok=True)


@app.post("/api/attachments/order")
def reorder():
    ids = request.get_json(force=True).get("ids", [])
    with _lock:
        by_id = {i["id"]: i for i in manifest()}
        ordered = [by_id.pop(i) for i in ids if i in by_id] + list(by_id.values())
        save_manifest(ordered)
    return jsonify(ok=True)


@app.get("/api/attachments/<att_id>/thumb")
def attachment_thumb(att_id):
    item = find(att_id)
    data = (UPLOADS / att_id).read_bytes()
    img = F.thumbnail(data, item["kind"], item["rotation"])
    mime = "image/png" if img[:4] == b"\x89PNG" else "image/jpeg"
    return send_file(io.BytesIO(img), mimetype=mime, max_age=0)


# --------------------------------------------------------------------------- routes: build


@app.post("/api/build")
def build():
    body = request.get_json(force=True)
    values = body.get("values", {})
    out = resolve_output(body.get("filename", ""))
    attachments = [{**i, "data": (UPLOADS / i["id"]).read_bytes()} for i in manifest()]
    signature = SIGNATURE.read_bytes() if SIGNATURE.exists() else None
    try:
        result = F.build(TEMPLATE, values, signature, attachments, out, signature_scale())
    except Exception as e:  # surface the reason in the UI instead of a bare 500
        app.logger.exception("build failed")
        return jsonify(error=f"Building the PDF failed: {e}"), 500
    _write_json(DRAFT, values)
    update_profile(
        place=F.place_from(values.get(F.PLACE_DATE_FIELD, "")),
        fields={k: values.get(k, "") for k in F.PERSONAL_FIELDS},
    )
    LAST_OUTPUT.write_text(result["path"], encoding="utf-8")
    return jsonify(result)


def _last_output() -> Path:
    try:
        p = Path(LAST_OUTPUT.read_text(encoding="utf-8").strip())
    except FileNotFoundError:
        abort(404)
    if not p.exists():
        abort(404)
    return p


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


def main() -> None:
    global TEMPLATE
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--template", type=Path, default=TEMPLATE, help="the fillable MPI travel-expense form")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="don't open a browser tab")
    args = ap.parse_args()
    TEMPLATE = args.template.expanduser().resolve()
    if not TEMPLATE.exists():
        sys.exit(f"Form template not found: {TEMPLATE}")
    port = _free_port(args.port)
    url = f"http://127.0.0.1:{port}/"
    print(f"\n  Travel expense claim → {url}\n  (Ctrl+C to quit)\n", flush=True)
    if not args.no_browser:
        threading.Timer(0.8, webbrowser.open, args=(url,)).start()
    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
