#!/usr/bin/env python3
"""Business trips at the MPI: the travel request before the trip, the reimbursement claim after it.
Fill and sign each form in the browser, add receipts to the claim, get one PDF per form.

Run:  ./run.sh            (or: .venv/bin/python app.py [--port 8765])
      ./run.sh --import FOLDER_OR_PDF...   (add earlier requests and claims to the list)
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
APP_NAME = "easy_MPI_form"
# Personal data and PDFs are kept outside the app's folder, so copying or zipping the folder never
# hands them over. Where exactly is set in set_dirs(), from main().
DATA = OUTPUT = MISSIONS = PROFILE = SIGNATURE = KEY_FILE = OPENER = FORMS_DIR = Path()
COOKIE = ""
CLIENT_HEADER = ("X-Requested-With", "easy-mpi-form")
MISSION_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{4}")  # creation time + random suffix
# in a mission's folder: the values typed into each form, and where its PDF was last written
PART_FILES = {"request": ("request.json", "request_build.json"), "claim": ("draft.json", "build.json")}

app = Flask(__name__, static_folder=str(ROOT / "static"), static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 80 * 1024 * 1024
TEMPLATES: dict = {}  # form kind -> the blank fillable form, which each person adds once (see setup)
KEY = ""  # set in main()
_forms: dict = {}  # form kind -> its fields, see F.describe_form
_backgrounds: dict = {}  # form kind -> PNG of the empty form
_lock = threading.Lock()


# --------------------------------------------------------------------------- storage helpers


def default_data_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / APP_NAME


def default_output_dir() -> Path:
    """The PDFs go where people look for their documents."""
    docs = Path.home() / "Documents"
    if sys.platform != "darwin":
        try:  # the Documents folder may have another name, e.g. in another language
            found = subprocess.run(["xdg-user-dir", "DOCUMENTS"], capture_output=True, text=True, timeout=5).stdout
            if found.strip() and Path(found.strip()) != Path.home():
                docs = Path(found.strip())
        except (OSError, subprocess.SubprocessError):
            pass
    return docs / "MPI business trips"


def set_dirs(data: Path, output: Path) -> None:
    global DATA, OUTPUT, MISSIONS, PROFILE, SIGNATURE, KEY_FILE, OPENER, FORMS_DIR, COOKIE
    DATA, OUTPUT = data, output
    MISSIONS = DATA / "missions"  # one folder per business trip, see Mission
    PROFILE = DATA / "profile.json"  # name, address… and the signature size, kept between trips
    SIGNATURE = DATA / "signature.png"
    KEY_FILE = DATA / "key"  # secret in the link the app opens; the browser then keeps it in a cookie
    # The blank forms. They belong to the MPI's administration, so they aren't in the app: each person
    # downloads them from MAX and adds them on the setup page.
    FORMS_DIR = DATA / "forms"
    TEMPLATES.update({kind: FORMS_DIR / f"{kind}.pdf" for kind in F.FORMS})
    # Linux: the browser is given this file, which redirects to the link. It's not in DATA, as browsers
    # installed as snaps (Ubuntu) can't read hidden folders like ~/.local.
    OPENER = OUTPUT / ".open.html"
    # 127.0.0.1 cookies are shared by all ports, so each data folder gets its own cookie name
    COOKIE = "easy_mpi_form_" + hashlib.sha256(str(DATA).encode()).hexdigest()[:8]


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


_fingerprints: dict = {}  # form kind -> (size and time of its file, whether it's the right version)


def form_ok(kind: str) -> bool:
    """Is this blank form there, and the version the app is made for? An update of the app for a new
    version of a form makes everyone add the new form."""
    try:
        st = TEMPLATES[kind].stat()
    except FileNotFoundError:
        return False
    stamp = (st.st_size, st.st_mtime_ns)
    if _fingerprints.get(kind, (None,))[0] != stamp:
        _fingerprints[kind] = (stamp, F.is_version(TEMPLATES[kind], F.FORMS[kind]))
    return _fingerprints[kind][1]


def forms_ready() -> bool:
    return all(form_ok(kind) for kind in F.FORMS)


def form(kind: str) -> dict:
    if kind not in _forms:
        _forms[kind] = F.describe_form(TEMPLATES[kind], F.FORMS[kind])
    return _forms[kind]


# --------------------------------------------------------------------------- missions


class Part:
    """One form of a mission, its request or its claim: the values typed in, and where its PDF went."""

    def __init__(self, mission: Mission, kind: str):
        self.mission = mission
        self.kind = kind
        self.spec = F.FORMS[kind]
        values_name, build_name = PART_FILES[kind]
        self.values_file = mission.dir / values_name
        self.build_file = mission.dir / build_name

    def values(self) -> dict | None:
        return _read_json(self.values_file, None)

    def last_build(self) -> dict | None:
        b = _read_json(self.build_file, None)
        return b if b and Path(b.get("path", "")).exists() else None

    def has_content(self) -> bool:
        """Anything beyond what a new form starts with (profile fields, place and date)?"""
        if self.build_file.exists() or (self.kind == "claim" and self.mission.items()):
            return True
        blank = F.blank_values(form(self.kind), self.spec)
        skip = {*self.spec.personal_fields, self.spec.place_date_field}
        return any(v != blank.get(k) for k, v in (self.values() or {}).items() if k not in skip)


class Mission:
    """One business trip = one folder: its request (request.json, request_build.json) and its
    reimbursement claim (draft.json, manifest.json + receipts/, build.json). Edited in place."""

    def __init__(self, mid: str):
        self.id = mid
        self.dir = MISSIONS / mid
        self.manifest = self.dir / "manifest.json"  # the claim's receipts, in order
        self.receipts = self.dir / "receipts"
        self.request = Part(self, "request")
        self.claim = Part(self, "claim")

    @staticmethod
    def new(created: dt.datetime | None = None) -> Mission:
        return Mission(f"{created or dt.datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}")

    def part(self, kind: str) -> Part:
        return self.request if kind == "request" else self.claim

    def items(self) -> list[dict]:
        return _read_json(self.manifest, [])

    def save_items(self, items: list[dict]) -> None:
        _write_json(self.manifest, items)

    def has_content(self) -> bool:
        return self.request.has_content() or self.claim.has_content()

    def start(self) -> dt.date:
        """When the trip starts, as far as its forms say; else when the mission was created."""
        for part in (self.request, self.claim):
            values = part.values() or {}
            for k in (*part.spec.span_fields[:1], *part.spec.start_fields):
                if day := F.parse_date(values.get(k)):
                    return day
        return dt.datetime.strptime(self.id[:8], "%Y%m%d").date()


def all_missions() -> list[Mission]:
    if not MISSIONS.is_dir():
        return []
    return [Mission(p.name) for p in MISSIONS.iterdir() if p.is_dir() and MISSION_ID.fullmatch(p.name)]


def mission(mid: str) -> Mission:
    if not MISSION_ID.fullmatch(mid):
        abort(404)
    return Mission(mid)  # its folder is made when something is saved in it


def part_of(mid: str, kind: str) -> Part:
    if kind not in F.FORMS:
        abort(404)
    return mission(mid).part(kind)


def _span(texts) -> str:
    """'first – last' of the dates filled in, all in one format."""
    texts = [t for t in map(F.one_line, texts) if t]
    shown = [d.strftime(F.DATE_FORMAT) if (d := F.parse_date(t)) else t for t in texts]
    return " – ".join(dict.fromkeys((shown[0], shown[-1]))) if shown else ""


def part_summary(p: Part) -> dict | None:
    if not p.has_content():
        return None
    v = p.values() or {}
    b = p.last_build()
    files = [p.values_file, p.mission.manifest] if p.kind == "claim" else [p.values_file]
    edited = max((f.stat().st_mtime for f in files if f.exists()), default=p.mission.dir.stat().st_mtime)
    return {
        "destination": F.one_line(v.get("Reiseziel")),
        "purpose": F.one_line(v.get("Reisezweck")),
        "dates": _span(v.get(k) for k in p.spec.span_fields),
        "receipts": len(p.mission.items()) if p.kind == "claim" else 0,
        "edited": dt.datetime.fromtimestamp(edited).isoformat(timespec="minutes"),
        "pdf": b and {"name": Path(b["path"]).name, "built": b.get("built", ""), "imported": bool(b.get("source")),
                      "changedSince": edited > p.build_file.stat().st_mtime},
    }


def initial_values(p: Part) -> dict:
    """The form as saved; a new one starts from the profile and, for a claim, from the trip's request."""
    spec = p.spec
    values = F.blank_values(form(p.kind), spec)
    saved = p.values()
    profile = _read_json(PROFILE, {})
    if saved is not None:
        values.update(saved)
    else:
        values.update({k: v for k, v in profile.get("fields", {}).items() if k in values})
        if p.kind == "claim" and (req := p.mission.request.values()):
            values.update({k: v for k, v in F.claim_from_request(req).items() if k in values})
    place = F.place_from(values.get(spec.place_date_field, "")) or profile.get("place", "")
    values[spec.place_date_field] = F.place_and_date(place)
    return values


def default_filename(values: dict, p: Part) -> str:
    b = p.last_build()
    if b and not b.get("source"):  # making the PDF again replaces it (unless it is a form imported as is)
        path = Path(b["path"])
        return path.name if path.parent == OUTPUT else str(path)
    dest = re.sub(r"[^\w-]+", "_", F.one_line(values.get("Reiseziel")), flags=re.UNICODE)[:40].strip("_")
    return f"{p.spec.file_prefix}_{dt.date.today().isoformat()}{'_' + dest if dest else ''}.pdf"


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


LOCKED_PAGE = """<!doctype html><meta charset="utf-8"><title>Business trips</title>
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
    if request.path.startswith("/api/") and request.path != "/api/setup" and not forms_ready():
        return jsonify(error="First add the two blank forms.", setup=True), 409


# --------------------------------------------------------------------------- routes: the blank forms


def setup_state() -> dict:
    return {"ready": forms_ready(),
            "forms": [{"kind": kind, "title": spec.title, "file": spec.download_name, "ok": form_ok(kind)}
                      for kind, spec in F.FORMS.items()]}


@app.get("/api/setup")
def get_setup():
    return jsonify(setup_state())


@app.post("/api/setup")
def add_forms():
    """The blank forms, downloaded from MAX: recognised by their heading and fields, emptied if filled in."""
    results = []
    for f in request.files.getlist("file"):
        name = f.filename or "PDF"
        try:
            kind, blank, emptied = F.check_form(f.read())
        except ValueError as e:
            results.append({"name": name, "ok": False, "message": str(e)})
            continue
        with _lock:
            make_private(FORMS_DIR)
            tmp = TEMPLATES[kind].with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as out:
                out.write(blank)
            tmp.replace(TEMPLATES[kind])
            _forms.pop(kind, None)
            _backgrounds.pop(kind, None)
        note = f" (the {emptied} filled-in fields were emptied)" if emptied else ""
        results.append({"name": name, "ok": True, "kind": kind,
                        "message": f"{F.FORMS[kind].title}: added{note}."})
    return jsonify(results=results, **setup_state())


# --------------------------------------------------------------------------- routes: page + list of trips


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/forms/<kind>.png")
def form_png(kind):
    if kind not in F.FORMS:
        abort(404)
    if kind not in _backgrounds:
        _backgrounds[kind] = F.render_background(TEMPLATES[kind])
    return send_file(io.BytesIO(_backgrounds[kind]), mimetype="image/png", max_age=3600)


@app.get("/api/missions")
def list_missions():
    rows = [{"id": m.id, "start": m.start().isoformat(), "request": part_summary(m.request),
             "claim": part_summary(m.claim)} for m in all_missions() if m.has_content()]
    rows.sort(key=lambda r: (r["start"], r["id"]), reverse=True)  # latest trip first
    return jsonify(missions=rows)


@app.post("/api/missions")
def new_mission():
    return jsonify(id=Mission.new().id)


@app.delete("/api/missions/<mid>")
def delete_mission(mid):
    with _lock:
        shutil.rmtree(mission(mid).dir, ignore_errors=True)
    return jsonify(ok=True)


# --------------------------------------------------------------------------- routes: one form of a trip


def state(p: Part) -> dict:
    values = initial_values(p)
    fm = form(p.kind)
    return dict(
        missionId=p.mission.id,
        form=p.kind,
        lastBuild=p.last_build(),
        fields=fm["fields"],
        pageWidthPt=fm["pageWidthPt"],
        pageHeightPt=fm["pageHeightPt"],
        signatureBox=fm["signatureBox"],
        exclusivePairs=p.spec.exclusive_pairs,
        placeDateField=p.spec.place_date_field,
        spanFields=p.spec.span_fields,
        values=values,
        **signature_info(p.kind),
        attachments=[public(i) for i in p.mission.items()] if p.kind == "claim" else [],
        defaultFilename=default_filename(values, p),
        outputDir=str(OUTPUT),
    )


@app.get("/api/missions/<mid>/<kind>")
def get_part(mid, kind):
    return jsonify(state(part_of(mid, kind)))


@app.post("/api/missions/<mid>/<kind>/draft")
def save_draft(mid, kind):
    p = part_of(mid, kind)
    values = request.get_json(force=True).get("values", {})
    _write_json(p.values_file, values)
    return jsonify(ok=True, defaultFilename=default_filename(values, p))


@app.post("/api/missions/<mid>/<kind>/build")
def build(mid, kind):
    p = part_of(mid, kind)
    body = request.get_json(force=True)
    values = body.get("values", {})
    out = resolve_output(body.get("filename", ""))
    m = p.mission
    attachments = [{**i, "data": (m.receipts / i["id"]).read_bytes()} for i in m.items()] if kind == "claim" else []
    signature = SIGNATURE.read_bytes() if SIGNATURE.exists() else None
    try:
        result = F.build(TEMPLATES[kind], p.spec, values, signature, attachments, out, signature_scale())
    except Exception as e:  # surface the reason in the UI instead of a bare 500
        app.logger.exception("build failed")
        return jsonify(error=f"Building the PDF failed: {e}"), 500
    _write_json(p.values_file, values)
    fields = _read_json(PROFILE, {}).get("fields", {})
    update_profile(place=F.place_from(values.get(p.spec.place_date_field, "")),
                   fields={**fields, **{k: values.get(k, "") for k in p.spec.personal_fields}})
    _write_json(p.build_file, {**result, "built": dt.datetime.now().isoformat(timespec="seconds")})  # last
    return jsonify(result)


def _last_output(p: Part) -> Path:
    b = p.last_build()
    if not b:
        abort(404)
    return Path(b["path"])


@app.get("/api/missions/<mid>/<kind>/pdf")
def output_pdf(mid, kind):
    return send_file(_last_output(part_of(mid, kind)), mimetype="application/pdf", max_age=0)


@app.post("/api/missions/<mid>/<kind>/open")
def open_output(mid, kind):
    p = _last_output(part_of(mid, kind))
    target = p.parent if request.get_json(force=True).get("what") == "folder" else p
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    try:
        subprocess.Popen([opener, str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        return jsonify(error=f"'{opener}' not found; the file is at {p}"), 500
    return jsonify(ok=True)


# --------------------------------------------------------------------------- routes: signature


def update_profile(**changes) -> dict:
    profile = {**_read_json(PROFILE, {}), **changes}
    _write_json(PROFILE, profile)
    return profile


def signature_scale() -> float:
    return F.clamp_scale(_read_json(PROFILE, {}).get("signatureScale", 1.0))


def signature_info(kind: str) -> dict:
    """Whether we have a signature, and where exactly it lands on this form's page (in %)."""
    scale = signature_scale()
    if not SIGNATURE.exists():
        return {"hasSignature": False, "signaturePlacement": None, "signatureScale": scale}
    fm = form(kind)
    page = F.pymupdf.Rect(0, 0, fm["pageWidthPt"], fm["pageHeightPt"])
    rect = F.signature_rect(SIGNATURE.read_bytes(), F.FORMS[kind], scale)
    return {"hasSignature": True, "signaturePlacement": F.rect_pct(rect, page), "signatureScale": scale}


def _form_arg() -> str:
    kind = request.args.get("form", "claim")
    if kind not in F.FORMS:
        abort(404)
    return kind


@app.post("/api/signature/scale")
def set_signature_scale():
    update_profile(signatureScale=F.clamp_scale(request.get_json(force=True).get("scale")))
    return jsonify(signature_info(_form_arg()))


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
    return jsonify(signature_info(_form_arg()))


@app.delete("/api/signature")
def delete_signature():
    SIGNATURE.unlink(missing_ok=True)
    return jsonify(signature_info(_form_arg()))


# --------------------------------------------------------------------------- routes: receipts of a claim


def find(m: Mission, rid: str) -> dict:
    for item in m.items():
        if item["id"] == rid:
            return item
    abort(404)


@app.post("/api/missions/<mid>/claim/receipts")
def add_receipt(mid):
    m = mission(mid)
    f = request.files.get("file")
    if not f:
        return jsonify(error="No file received."), 400
    data = f.read()
    try:
        kind = F.sniff(data)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    rid = uuid.uuid4().hex[:12]
    m.receipts.mkdir(parents=True, exist_ok=True)
    (m.receipts / rid).write_bytes(data)
    item = {
        "id": rid,
        "name": Path(f.filename or "receipt").name,
        "kind": kind,
        "caption": request.form.get("caption", ""),
        "rotation": 0,
        "pages": F.pdf_page_count(data) if kind == "pdf" else 1,
    }
    with _lock:
        m.save_items(m.items() + [item])
    return jsonify(public(item))


@app.patch("/api/missions/<mid>/claim/receipts/<rid>")
def edit_receipt(mid, rid):
    body = request.get_json(force=True)
    m = mission(mid)
    with _lock:
        items = m.items()
        for item in items:
            if item["id"] == rid:
                if "caption" in body:
                    item["caption"] = str(body["caption"])[:200]
                if "rotation" in body:
                    item["rotation"] = int(body["rotation"]) % 360
                m.save_items(items)
                return jsonify(public(item))
    abort(404)


@app.delete("/api/missions/<mid>/claim/receipts/<rid>")
def delete_receipt(mid, rid):
    m = mission(mid)
    with _lock:
        m.save_items([i for i in m.items() if i["id"] != rid])
        (m.receipts / rid).unlink(missing_ok=True)
    return jsonify(ok=True)


@app.post("/api/missions/<mid>/claim/receipts/order")
def reorder_receipts(mid):
    ids = request.get_json(force=True).get("ids", [])
    m = mission(mid)
    with _lock:
        by_id = {i["id"]: i for i in m.items()}
        m.save_items([by_id.pop(i) for i in ids if i in by_id] + list(by_id.values()))
    return jsonify(ok=True)


@app.get("/api/missions/<mid>/claim/receipts/<rid>/thumb")
def receipt_thumb(mid, rid):
    m = mission(mid)
    item = find(m, rid)
    img = F.thumbnail((m.receipts / rid).read_bytes(), item["kind"], item["rotation"])
    mime = "image/png" if img[:4] == b"\x89PNG" else "image/jpeg"
    return send_file(io.BytesIO(img), mimetype=mime, max_age=0)


# --------------------------------------------------------------------------- earlier data + import


def move_out_of_app_folder() -> None:
    """Earlier versions kept data/ and output/ in the app's folder, where copying or zipping the folder
    would hand them over: move them to their own places."""
    old_output = ROOT / "output"
    for old, new in ((ROOT / "data", DATA), (old_output, OUTPUT)):
        if not old.is_dir():
            continue
        if new.exists() and any(new.iterdir()):
            print(f"  ! Not moved: {old}, as {new} already has files. Move what you need by hand.", file=sys.stderr)
            continue
        new.parent.mkdir(parents=True, exist_ok=True)
        if new.exists():
            new.rmdir()
        shutil.move(str(old), str(new))
        print(f"  Moved {old} → {new}")
    for m in all_missions():  # the records of where each PDF was made
        for p in (m.request, m.claim):
            b = _read_json(p.build_file, None)
            path = Path((b or {}).get("path", ""))
            if b and path.is_relative_to(old_output) and (moved := OUTPUT / path.relative_to(old_output)).exists():
                st = p.build_file.stat()
                _write_json(p.build_file, {**b, "path": str(moved)})
                os.utime(p.build_file, (st.st_atime, st.st_mtime))  # keeps "changed since its PDF" right


def migrate() -> None:
    """Before travel requests, claims were kept in data/claims/ and the one shown in active_claim.txt."""
    old = DATA / "claims"
    if old.is_dir() and not MISSIONS.exists():
        old.rename(MISSIONS)
    for stale in ("active_claim.txt", "open.html"):
        (DATA / stale).unlink(missing_ok=True)


def drop_empty_missions() -> None:
    for m in all_missions():
        if not m.has_content():
            shutil.rmtree(m.dir, ignore_errors=True)


def _built_at(path: Path) -> str:
    return dt.datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")


def read_any(pdf: Path) -> tuple[str, dict, list[dict], bool]:
    """(form kind, values, receipts, filled in a PDF viewer?) of a request or claim PDF."""
    fields = F.read_fields(pdf)
    if fields:  # filled in a PDF viewer: the fields are still there
        names = {k: {f["name"] for f in form(k)["fields"]} for k in F.FORMS}
        kind = max(F.FORMS, key=lambda k: len(fields.keys() & names[k]))
        if len(fields.keys() & names[kind]) < 0.8 * len(names[kind]):
            raise ValueError("a PDF form, but not one of the two this app knows")
        return kind, {k: v for k, v in fields.items() if k in names[kind]}, [], True
    kind = F.made_by_app(pdf)
    if not kind:
        raise ValueError("no form fields to read (a printed or scanned form can't be read back)")
    values, receipts = F.read_back(pdf, TEMPLATES[kind])
    return kind, values, receipts, False


def _trip_key(values: dict) -> tuple:
    return tuple(F.one_line(values.get(k)).lower() for k in ("Reiseziel", "Reisezweck", "am/vom", "bis"))


def import_pdfs(paths: list[Path]) -> None:
    """Add earlier requests and claims to the list: PDFs this app made (form values and receipts are
    read back) and forms filled in a PDF viewer. Folders are searched for PDFs."""
    files = []
    for path in paths:
        path = path.expanduser().resolve()
        files += sorted(path.rglob("*.pdf")) if path.is_dir() else [path]
    # newest first: of two copies of the same request, the later one (e.g. the signed one) is kept
    files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    existing = all_missions()
    known = {b["path"] for m in existing for p in (m.request, m.claim) if (b := _read_json(p.build_file, None))}
    trips = {_trip_key(v) for m in existing if (v := m.request.values())}
    added = []
    for pdf in files:
        if str(pdf) in known:
            print(f"  = {pdf.name}: already in the list")
            continue
        try:
            kind, values, receipts, filled_in_viewer = read_any(pdf)
        except Exception as e:
            print(f"  ✗ {pdf.name}: {e}")
            continue
        if kind == "request":
            if _trip_key(values) in trips:
                print(f"  = {pdf.name}: same request as one already in the list")
                continue
            trips.add(_trip_key(values))
        m = Mission.new(dt.datetime.fromtimestamp(pdf.stat().st_mtime))
        p = m.part(kind)
        m.dir.mkdir(parents=True)
        items = []
        for r in receipts:
            m.receipts.mkdir(exist_ok=True)
            rid = uuid.uuid4().hex[:12]
            (m.receipts / rid).write_bytes(r["data"])
            items.append({"id": rid, "name": r["name"], "kind": "pdf", "caption": "", "rotation": 0, "pages": r["pages"]})
        if items:
            m.save_items(items)
        _write_json(p.values_file, values)
        _write_json(p.build_file, {"path": str(pdf), "pages": F.pdf_page_count(pdf.read_bytes()),
                                   "bytes": pdf.stat().st_size, "date": values.get(p.spec.place_date_field, ""),
                                   "built": _built_at(pdf), **({"source": True} if filled_in_viewer else {})})
        known.add(str(pdf))
        added.append(m)
        what = "request" if kind == "request" else f"reimbursement, {len(items)} receipt(s)"
        print(f"  ✓ {pdf.name}: {F.one_line(values.get('Reiseziel')) or '(no destination)'} ({what})")
    link_missions(added)


def _gap(r: Mission, c: Mission) -> int | None:
    """Days between the start of official business in a request and in a claim."""
    rv, cv = r.request.values() or {}, c.claim.values() or {}
    a = [d for k in F.REQUEST.start_fields if (d := F.parse_date(rv.get(k)))]
    b = [d for k in F.CLAIM.start_fields if (d := F.parse_date(cv.get(k)))]
    return min((abs((x - y).days) for x in a for y in b), default=None)


def link_missions(added: list[Mission]) -> None:
    """Join each imported request with the claim of the same trip, or each imported claim with its
    request: official business starting at most a week apart, closest first."""
    new = {m.id for m in added}
    missions = [m for m in all_missions() if m.has_content()]
    requests = [m for m in missions if m.request.has_content() and not m.claim.has_content()]
    claims = [m for m in missions if m.claim.has_content() and not m.request.has_content()]
    pairs = sorted((gap, r.id, c.id) for r in requests for c in claims
                   if (r.id in new or c.id in new) and (gap := _gap(r, c)) is not None and gap <= 7)
    joined: set[str] = set()
    for _, rid, cid in pairs:
        if rid in joined or cid in joined:
            continue
        joined |= {rid, cid}
        r, c = Mission(rid), Mission(cid)
        for f in (r.request.values_file, r.request.build_file):
            if f.exists():
                f.replace(c.dir / f.name)
        shutil.rmtree(r.dir, ignore_errors=True)
        print(f"  ↔ {F.one_line((c.request.values() or {}).get('Reiseziel'))}: request joined with its reimbursement")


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
                           f'<title>Business trips</title><p><a href="{link}">Open the business trips</a></p>')
    webbrowser.open(OPENER.as_uri())


def main() -> None:
    global KEY
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, help=f"where your signature, profile and trips are kept "
                                              f"(default: {default_data_dir()})")
    ap.add_argument("--output", type=Path, help="where the PDFs go (default: the folder 'MPI business trips' "
                                                "in your Documents)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="don't open a browser tab")
    ap.add_argument("--import", dest="import_pdfs", nargs="+", type=Path, metavar="PDF_OR_FOLDER",
                    help="add earlier requests and claims to the list, then exit: PDFs made by this app "
                         "and forms filled in a PDF viewer")
    args = ap.parse_args()
    set_dirs((args.data or default_data_dir()).expanduser().resolve(),
             (args.output or default_output_dir()).expanduser().resolve())
    if args.data is None and args.output is None:
        move_out_of_app_folder()
    make_private(DATA)
    make_private(OUTPUT)
    migrate()
    if args.import_pdfs:
        if not forms_ready():
            sys.exit("First start the app (./run.sh) and add the two blank forms, then import.")
        import_pdfs(args.import_pdfs)
        return
    if forms_ready():
        drop_empty_missions()
    KEY = load_key()
    port = _free_port(args.port)
    url = f"http://127.0.0.1:{port}/?key={KEY}"
    print(f"\n  Business trips → {url}\n  (this link holds your private key: don't share it; Ctrl+C to quit)\n"
          f"  Your PDFs are saved in {OUTPUT}\n", flush=True)
    if not forms_ready():
        print("  First, add the two blank forms from MAX: the page that opens tells you how.\n", flush=True)
    if not args.no_browser:
        threading.Timer(0.8, open_browser, args=(url,)).start()
    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
