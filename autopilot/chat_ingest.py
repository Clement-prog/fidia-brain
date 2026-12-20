"""Ingestion sécurisée de fichiers et d'archives .zip pour le chat flottant Carbon (RO).

Réutilise autopilot.zip_import pour les contrôles d'archive (zip-slip, liens symboliques,
entrées chiffrées, doublons, taux de compression, extraction octet par octet sans droit +x).
Plafonds stricts du chat :
  - 20 Mo par fichier ou archive .zip
  - 50 Mo décompressés par archive / par session
  - 200 fichiers maximum par archive / par session
  - 500 Mo pour l'ensemble des sessions
  - purge automatique après 6 h d'inactivité (dépôt ou message)
Les plafonds sont calculés sur le disque, sous verrou : des envois simultanés ne peuvent pas les contourner.
Les PDF sont lus dans une enveloppe sans réseau ni privilège (chat_sandbox.pdf_argv).
Formats directs acceptés : .md, .txt, .json, .csv, .pdf, .docx, images (.png, .jpg, .jpeg,
.webp, .gif), .zip. Aucun fichier importé n'est jamais exécuté.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import threading
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from . import chat_sandbox as cs
from . import zip_import as zi
from .config import Config

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_ZIP_EXTRACTED = 50 * 1024 * 1024
MAX_ZIP_FILES = 200
MAX_SESSION_BYTES = 50 * 1024 * 1024
MAX_SESSION_FILES = 200
MAX_GLOBAL_BYTES = 500 * 1024 * 1024
MAX_EXCERPT_CHARS = 4000
MAX_CONTEXT_CHARS = 18000
MAX_LIST_CHARS = 20000
MAX_DOCX_XML_BYTES = 5 * 1024 * 1024
MAX_PDF_PAGES = 20
PDF_TIMEOUT_S = 15
MAX_PDF_PER_IMPORT = 10              # PDF lus par archive ; les suivants restent consultables, sans extrait
MAX_PDF_TEXT_BYTES = 200_000
SESSION_TTL_S = 6 * 3600

TEXT_EXT = {".md", ".txt", ".json", ".csv"}
ZIP_EXTRA_TEXT_EXT = {".yaml", ".yml", ".toml", ".ini", ".cfg", ".log", ".xml", ".sql",
                      ".py", ".js", ".ts", ".html", ".htm", ".css", ".rst", ".sh"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
PDF_EXT = {".pdf"}
DOCX_EXT = {".docx"}
ZIP_EXT = {".zip"}
DIRECT_EXT = TEXT_EXT | IMAGE_EXT | PDF_EXT | DOCX_EXT | ZIP_EXT

SESSION_RE = re.compile(r"^[a-f0-9]{16,32}$")
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
MANIFEST = "manifeste.json"
LOCK = threading.RLock()              # dépôt, manifeste, purge et suppression : un seul à la fois
WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class IngestError(ValueError):
    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.code = code


def default_base_dir() -> Path:
    return Config.from_env().var_dir / "chat_uploads"


def new_session_id() -> str:
    return uuid.uuid4().hex


def valid_session_id(sid: str) -> str:
    s = str(sid or "").strip().lower()
    if not SESSION_RE.match(s):
        raise IngestError("Identifiant de session invalide.", 400)
    return s


def session_dir(base_dir: Path, sid: str, create: bool = False) -> Path:
    sid = valid_session_id(sid)
    base = Path(base_dir).resolve()
    target = (base / sid).resolve()
    if target.parent != base:
        raise IngestError("Chemin de session invalide.", 400)
    if create:
        target.mkdir(parents=True, exist_ok=True)
        os.chmod(base, 0o700)
        os.chmod(target, 0o700)
    return target


def manifest_path(sdir: Path) -> Path:
    return sdir / MANIFEST


def safe_filename(raw_name: str) -> str:
    name = os.path.basename(str(raw_name or "").replace("\\", "/")).strip()
    if not name or name in (".", "..") or "\x00" in name:
        raise IngestError("Nom de fichier invalide.", 400)
    stem, ext = os.path.splitext(name)
    ext = ext.lower()
    stem = SAFE_NAME_RE.sub("_", stem).strip("._-")[:80] or "fichier"
    if f"{stem}{ext}".lower() == MANIFEST:      # nom réservé au suivi de la session
        stem = "fichier_" + stem
    return f"{stem}{ext}"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _unique_path(directory: Path, filename: str) -> Path:
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem, ext = os.path.splitext(filename)
    for i in range(2, 1000):
        cand = directory / f"{stem}_{i}{ext}"
        if not cand.exists():
            return cand
    raise IngestError("Trop de fichiers portant le même nom.", 409)


def _trim(text: str, limit: int = MAX_EXCERPT_CHARS) -> tuple[str, bool]:
    clean = text.replace("\x00", "").strip()
    if len(clean) <= limit:
        return clean, False
    return clean[:limit] + "\n[… extrait tronqué …]", True


def _extract_text(path: Path) -> tuple[str, str, str]:
    raw = path.read_bytes()
    text = raw[:MAX_EXCERPT_CHARS * 4].decode("utf-8", errors="replace")
    excerpt, cut = _trim(text)
    if cut or len(raw) > MAX_EXCERPT_CHARS * 4:
        return "partiel", f"texte ({len(raw)} octets, extrait)", excerpt
    return "lu", f"texte ({len(raw)} octets)", excerpt


class _DocxRefused(ValueError):
    pass


class _DocxText:
    """Lecture en un seul passage, sans construire l'arbre : le temps reste proportionnel à la taille du fichier."""
    MAX_DEPTH = 200

    def __init__(self):
        self.paragraphs, self.current, self.depth, self.in_text = [], [], 0, False

    def doctype(self, *_):              # appelé quel que soit l'encodage du XML
        raise _DocxRefused("XML avec entités")

    def start(self, tag, _attrs):
        self.depth += 1
        if self.depth > self.MAX_DEPTH:
            raise _DocxRefused("structure anormalement imbriquée")
        self.in_text = tag == f"{WORD_NS}t"

    def data(self, text):
        if self.in_text:
            self.current.append(text)

    def end(self, tag):
        self.depth -= 1
        self.in_text = False
        if tag == f"{WORD_NS}p" and self.current:
            self.paragraphs.append("".join(self.current))
            self.current = []

    def close(self):
        return None


def _extract_docx(path: Path) -> tuple[str, str, str]:
    try:
        with zipfile.ZipFile(path) as zf:
            if "word/document.xml" not in zf.namelist():
                return "non_lu", "docx sans word/document.xml", ""
            info = zf.getinfo("word/document.xml")
            if info.flag_bits & 0x1:
                return "erreur", "docx chiffré : contenu non lu", ""
            if info.file_size > MAX_DOCX_XML_BYTES:
                return "erreur", "docx XML trop volumineux (> 5 Mo)", ""
            with zf.open(info) as fh:
                data = fh.read(MAX_DOCX_XML_BYTES + 1)
            if len(data) > MAX_DOCX_XML_BYTES:
                return "erreur", "docx XML dépasse la limite autorisée", ""
    except Exception as exc:  # noqa: BLE001 — archive hostile : chiffrement, compression inconnue, flux tronqué…
        return "erreur", f"docx illisible ({exc.__class__.__name__})", ""
    reader = _DocxText()
    try:
        parser = ET.XMLParser(target=reader)
        parser.feed(data)
        parser.close()
    except _DocxRefused as exc:
        return "erreur", f"docx refusé ({exc})", ""
    except (ET.ParseError, ValueError, LookupError) as exc:
        return "erreur", f"XML docx invalide ({exc.__class__.__name__})", ""
    paragraphs = reader.paragraphs
    full = "\n".join(paragraphs)
    if not full.strip():
        return "partiel", "docx sans texte extractible", ""
    excerpt, cut = _trim(full)
    return ("partiel" if cut else "lu"), f"docx ({len(paragraphs)} paragraphe(s))", excerpt


def _extract_pdf(path: Path) -> tuple[str, str, str]:
    if not cs.systemd_available():
        return "non_lu", "PDF non lu : enveloppe de lecture indisponible", ""
    unit = f"fidia-brain-pdf-{uuid.uuid4().hex[:10]}"
    try:
        with open(path, "rb") as pdf:
            r = subprocess.run(cs.pdf_argv(unit, MAX_PDF_PAGES, MAX_PDF_TEXT_BYTES, PDF_TIMEOUT_S), stdin=pdf,
                               capture_output=True, text=True, timeout=PDF_TIMEOUT_S + 10, errors="replace")
    except subprocess.TimeoutExpired:
        subprocess.run(["systemctl", "stop", f"{unit}.service"], capture_output=True, timeout=15)
        return "erreur", "extraction PDF trop longue", ""
    except (OSError, cs.SandboxError):
        return "non_lu", "PDF non lu : enveloppe de lecture indisponible", ""
    head, _, body = r.stdout.partition("--texte--\n")
    m = re.search(r"^Pages:\s+(\d+)", head, re.M)
    pages = int(m.group(1)) if m else None
    if r.returncode != 0:
        return "erreur", "PDF illisible, protégé ou trop lourd à lire", ""
    text = body.strip()
    page_info = f"{pages} p." if pages is not None else "pages ?"
    if not text:
        return "partiel", f"PDF ({page_info}, aucun texte : scan probable)", ""
    excerpt, cut = _trim(text)
    limited = pages is not None and pages > MAX_PDF_PAGES
    status = "partiel" if (cut or limited) else "lu"
    suffix = f", {MAX_PDF_PAGES} premières p. extraites" if limited else ""
    return status, f"PDF ({page_info}{suffix})", excerpt


def _inspect_image(path: Path) -> tuple[str, str, str]:
    try:
        from PIL import Image
        with Image.open(path) as img:
            w, h = img.size
            fmt = img.format or path.suffix.lstrip(".").upper()
            mode = img.mode
        return "meta", f"image {fmt} {w}x{h} ({mode})", f"Image {fmt}, dimensions {w}×{h} px"
    except Exception as exc:  # noqa: BLE001
        return "erreur", f"image invalide ({exc})", ""


def inspect_file(path: Path, in_zip: bool = False) -> tuple[str, str, str]:
    """(statut, info, extrait). Ne lève jamais : un fichier anormal est signalé, pas fatal."""
    try:
        return _inspect(path, in_zip)
    except Exception as exc:  # noqa: BLE001
        return "erreur", f"lecture impossible ({exc.__class__.__name__})", ""


def _inspect(path: Path, in_zip: bool) -> tuple[str, str, str]:
    ext = path.suffix.lower()
    if ext in TEXT_EXT or (in_zip and ext in ZIP_EXTRA_TEXT_EXT):
        return _extract_text(path)
    if ext in DOCX_EXT:
        return _extract_docx(path)
    if ext in PDF_EXT:
        return _extract_pdf(path)
    if ext in IMAGE_EXT:
        return _inspect_image(path)
    return "non_lu", f"format non extrait ({ext or 'sans extension'})", ""


def load_manifest(base_dir: Path, sid: str) -> dict:
    sdir = session_dir(base_dir, sid, create=False)
    mp = manifest_path(sdir)
    if not mp.is_file():
        return {"session_id": valid_session_id(sid), "dir": str(sdir), "files": [],
                "total_bytes": 0, "updated_at": None}
    try:
        data = json.loads(mp.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("files"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"session_id": valid_session_id(sid), "dir": str(sdir), "files": [],
            "total_bytes": 0, "updated_at": None}


def _save_manifest(sdir: Path, manifest: dict):
    manifest["total_bytes"] = sum(int(f.get("taille") or 0) for f in manifest["files"])
    manifest["updated_at"] = time.time()
    tmp = sdir / f".{MANIFEST}.{uuid.uuid4().hex[:8]}"
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, manifest_path(sdir))


def disk_usage(directory: Path) -> tuple[int, int]:
    """(fichiers, octets) réellement présents."""
    files = size = 0
    for dirpath, _, names in os.walk(directory, followlinks=False):
        for n in names:
            try:
                size += os.lstat(os.path.join(dirpath, n)).st_size
                files += 1
            except OSError:
                continue
    return files, size


def _session_usage(sdir: Path) -> tuple[int, int]:
    files, size = disk_usage(sdir)
    mp = manifest_path(sdir)
    if mp.is_file():            # le suivi ne compte pas dans les plafonds
        files, size = files - 1, size - mp.stat().st_size
    return files, size


def _check_budget(sdir: Path, extra_files: int, extra_bytes: int, pending: int = 0):
    """Plafonds d'après le disque. `pending` : octets de l'archive en attente d'extraction, effacée ensuite."""
    files, size = _session_usage(sdir)
    if pending:
        files, size = files - 1, size - pending
    if files + extra_files > MAX_SESSION_FILES:
        raise IngestError(f"Limite de {MAX_SESSION_FILES} fichiers par session atteinte.", 413)
    if size + extra_bytes > MAX_SESSION_BYTES:
        raise IngestError("Limite de 50 Mo par session atteinte.", 413)
    if disk_usage(sdir.parent)[1] - pending + extra_bytes > MAX_GLOBAL_BYTES:
        raise IngestError("Espace des pièces jointes plein (500 Mo). Effacez une conversation avec « Nouveau ».", 507)


def ingest_bytes(base_dir: Path, sid: str, raw_name: str, data: bytes, keep=()) -> dict:
    """Ingère un fichier ou une archive .zip. Tout ou rien : en cas de refus, rien ne reste sur le disque."""
    name = safe_filename(raw_name)
    ext = os.path.splitext(name)[1].lower()
    if ext not in DIRECT_EXT:
        allowed = ", ".join(sorted(DIRECT_EXT))
        raise IngestError(f"Format refusé ({ext[:12] or 'sans extension'}). Formats autorisés : {allowed}.", 415)
    if not data:
        raise IngestError(f"Fichier vide : {name}", 400)
    if len(data) > MAX_UPLOAD_BYTES:
        raise IngestError(f"Fichier trop volumineux ({len(data) / 1e6:.1f} Mo ; 20 Mo max).", 413)
    sid = valid_session_id(sid)
    with LOCK:
        purge_expired(base_dir, keep={sid, *keep})
        sdir = session_dir(base_dir, sid, create=True)
        manifest = load_manifest(base_dir, sid)
        created: list[Path] = []              # tout ce que ce dépôt écrit, effacé si une étape échoue
        try:
            add = _add_zip if ext in ZIP_EXT else _add_file
            added = add(sdir, manifest, name, data, created)
            manifest["files"].extend(added)
            _save_manifest(sdir, manifest)
        except Exception as exc:
            for p in created:
                if p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
            if isinstance(exc, IngestError):
                raise
            if isinstance(exc, zi.ZipImportError):
                raise IngestError(str(exc), exc.code) from exc
            raise IngestError(f"Fichier anormal, refusé ({exc.__class__.__name__}) : {name}", 422) from exc
        return {"added": added, "manifest": public_manifest(manifest)}


def _entry(nom: str, origine: str, path: Path, taille: int, sha: str, seen: tuple[str, str, str]) -> dict:
    return {"id": uuid.uuid4().hex[:10], "nom": nom, "origine": origine, "chemin": str(path),
            "ext": path.suffix.lower(), "taille": taille, "sha256": sha,
            "statut": seen[0], "info": seen[1], "extrait": seen[2]}


def _add_file(sdir: Path, manifest: dict, name: str, data: bytes, created: list[Path]) -> list[dict]:
    _check_budget(sdir, 1, len(data))
    dest = _unique_path(sdir, name)
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
    created.append(dest)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.chmod(dest, 0o644)
    return [_entry(dest.name, "direct", dest, len(data), _sha256_bytes(data), inspect_file(dest))]


def _add_zip(sdir: Path, manifest: dict, name: str, data: bytes, created: list[Path]) -> list[dict]:
    tag = uuid.uuid4().hex[:8]
    raw = sdir / f"tmp_{tag}.zip"
    extract_root = sdir / f"zip_{tag}_{zi.slug(name)}"
    created += [raw, extract_root]
    raw.write_bytes(data)
    checked = zi.inspect(raw)
    n_files, declared = len(checked["plan"]), int(checked["declared_bytes"])
    if n_files > MAX_ZIP_FILES:
        raise IngestError(f"Archive refusée : {n_files} fichiers (max {MAX_ZIP_FILES}).", 413)
    if declared > MAX_ZIP_EXTRACTED:
        raise IngestError("Archive refusée : contenu décompressé > 50 Mo.", 413)
    _check_budget(sdir, n_files, declared, pending=len(data))
    res = zi.extract(raw, extract_root, checked)
    raw.unlink()
    added, pdfs = [], 0
    for f in res["files"]:
        path = Path(res["content_dir"]).joinpath(*f["chemin"].split("/"))
        pdfs += path.suffix.lower() in PDF_EXT
        if path.suffix.lower() in PDF_EXT and pdfs > MAX_PDF_PER_IMPORT:
            seen = ("non_lu", f"PDF sans extrait (au-delà de {MAX_PDF_PER_IMPORT} par archive)", "")
        else:
            seen = inspect_file(path, in_zip=True)
        added.append(_entry(f["chemin"], name, path, int(f["taille"]), f["sha256"], seen))
    if checked.get("ignored"):
        manifest.setdefault("ignored", []).extend({"archive": name, "nom": rel} for rel in checked["ignored"][:50])
    return added


def public_manifest(manifest: dict) -> dict:
    """Vue légère du manifeste pour l'API/UI (sans le corps complet des extraits)."""
    return {
        "session_id": manifest.get("session_id"),
        "count": len(manifest.get("files") or []),
        "total_bytes": int(manifest.get("total_bytes") or 0),
        "updated_at": manifest.get("updated_at"),
        "files": [
            {k: f.get(k) for k in ("id", "nom", "origine", "ext", "taille", "sha256", "statut", "info")}
            for f in (manifest.get("files") or [])
        ],
    }


def build_context(base_dir: Path, sid: str) -> str:
    """Bloc texte injecté dans la consigne Carbon, avec les chemins vus depuis son enveloppe."""
    sdir = str(session_dir(base_dir, sid))

    def seen(path: str) -> str:
        return cs.UPLOAD_MOUNT + path[len(sdir):] if path.startswith(sdir + os.sep) else "(chemin indisponible)"
    manifest = load_manifest(base_dir, sid)
    files = manifest.get("files") or []
    if not files:
        return ""
    lines = [
        f"PIÈCES JOINTES DE CETTE SESSION (en lecture seule dans {cs.UPLOAD_MOUNT}) :",
        f"Nombre de fichiers : {len(files)} · Taille totale : {manifest.get('total_bytes', 0)} octets",
    ]
    listed = 0
    for n, f in enumerate(files):
        line = (f"- [{f['statut']}] {f['nom'][-160:]} ({f['taille']} o, origine: {f['origine']}, "
                f"{f['info']}) → {seen(f['chemin'])}")
        listed += len(line)
        if listed > MAX_LIST_CHARS:
            lines.append(f"- … et {len(files) - n} autre(s) fichier(s) non listé(s)")
            break
        lines.append(line)
    lines.append("")
    lines.append("EXTRAITS (bornés ; utilise read_file sur le chemin exact pour lire davantage) :")
    used = 0
    for f in files:
        ext = (f.get("extrait") or "").strip()
        if not ext:
            continue
        block = f"\n--- {f['nom']} ({f['info']}) ---\n{ext}\n"
        if used + len(block) > MAX_CONTEXT_CHARS:
            remaining = MAX_CONTEXT_CHARS - used
            if remaining > 120:
                lines.append(block[:remaining] + "\n[… suite tronquée …]")
            lines.append("[… autres extraits omis, limite de contexte atteinte …]")
            break
        lines.append(block)
        used += len(block)
    return "\n".join(lines)


def touch_session(base_dir: Path, sid: str) -> None:
    """Un message envoyé compte comme une activité : la session ne doit pas être purgée en pleine conversation."""
    with LOCK:
        sdir = session_dir(base_dir, sid)
        for p in (sdir, manifest_path(sdir)):
            if p.exists():
                os.utime(p, None)


def delete_session(base_dir: Path, sid: str) -> bool:
    with LOCK:
        sdir = session_dir(base_dir, sid, create=False)
        if sdir.exists():
            shutil.rmtree(sdir, ignore_errors=True)
            return True
        return False


def purge_expired(base_dir: Path, max_age_s: int = SESSION_TTL_S, now: float | None = None, keep=()) -> int:
    """Efface les sessions inactives depuis `max_age_s`, sauf celles de `keep` (réponse en cours, dépôt en cours)."""
    base = Path(base_dir)
    now = time.time() if now is None else now
    removed = 0
    with LOCK:
        if not base.is_dir():
            return 0
        for child in list(base.iterdir()):
            if child.is_symlink() or not child.is_dir() or not SESSION_RE.match(child.name) or child.name in keep:
                continue
            try:
                mp = manifest_path(child)
                last = max(p.stat().st_mtime for p in (child, mp) if p.exists())
                if now - last > max_age_s:
                    shutil.rmtree(child, ignore_errors=True)
                    removed += 1
            except (OSError, ValueError):
                continue
    return removed


def parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, str], list[tuple[str, str, bytes]]]:
    """Parseur minimal RFC 7578 multipart/form-data (sans le module cgi déprécié)."""
    m = re.search(r'boundary=(?:"([^"]+)"|([^\s;]+))', content_type or "", re.I)
    if not m:
        raise IngestError("En-tête multipart invalide (boundary manquant).", 400)
    boundary = (m.group(1) or m.group(2)).encode("latin-1")
    delim = b"--" + boundary
    if not body.startswith(delim):
        raise IngestError("Corps multipart invalide.", 400)
    fields: dict[str, str] = {}
    files: list[tuple[str, str, bytes]] = []
    parts = body.split(delim)
    for part in parts[1:]:
        if part.startswith(b"--"):
            break
        if part.startswith(b"\r\n"):
            part = part[2:]
        elif part.startswith(b"\n"):
            part = part[1:]
        if b"\r\n\r\n" in part:
            head_raw, payload = part.split(b"\r\n\r\n", 1)
            sep = b"\r\n"
        elif b"\n\n" in part:
            head_raw, payload = part.split(b"\n\n", 1)
            sep = b"\n"
        else:
            continue
        if payload.endswith(sep):
            payload = payload[:-len(sep)]
        head = head_raw.decode("utf-8", errors="replace")
        disp = ""
        for line in head.splitlines():
            if line.lower().startswith("content-disposition:"):
                disp = line
                break
        nm = re.search(r'name="([^"]*)"', disp)
        if not nm:
            continue
        field_name = nm.group(1)
        fn = re.search(r'filename="([^"]*)"', disp)
        if fn:
            files.append((field_name, fn.group(1), payload))
        else:
            fields[field_name] = payload.decode("utf-8", errors="replace").strip()
    return fields, files
