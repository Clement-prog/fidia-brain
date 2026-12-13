#!/usr/bin/env python3
import json, os, pathlib, sqlite3, subprocess, sys, tempfile, threading, time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

TZ = ZoneInfo("Europe/Paris")
BRAIN_DIR = pathlib.Path("/srv/fidia-brain")
HIST_FILE = BRAIN_DIR / "history" / "chat_history.json"
HTML_FILE = BRAIN_DIR / "index.html"
GATEKEEPER = "/usr/local/libexec/fidia_horizon_gatekeeper.py"  # 07/11 refonte : lecture seule Horizon (hgk-1.0)
ORCHESTRATOR = "/usr/local/libexec/fidia_triad_orchestrator.py"
SNAPSHOT_READER = "/usr/local/libexec/fidia_snapshot_read.py"

# 12/12/2026 (brain-cockpit-1.0) : cockpit multi-projets. Le service lance app.py en mode isolé (python3 -I) :
# le dossier de Brain est ajouté explicitement pour trouver les modules autopilot/.
if str(BRAIN_DIR) not in sys.path:
    sys.path.insert(0, str(BRAIN_DIR))
from autopilot import webconsole as wc  # noqa: E402
from autopilot import guide as guide_mod  # noqa: E402
from autopilot import diagnostic as diag_mod  # noqa: E402
import voice_service  # noqa: E402  — brain-voice-diag-1.0 : module vocal partagé (Brain, Oral Trainer)
import user_profiles  # noqa: E402  — profils utilisateurs partagés (Clément = clés du serveur)

CONSOLE = wc.CONSOLE          # 🛠️ Console Horizon (historique) : ancienne console, droits inchangés
FREE = wc.GENERAL             # 💬 Chat Généraliste : réflexion libre, sans fichier ni outil

BRAIN_STATE = {
    "busy": False,
    "task": "En attente d'instruction",
    "engine": "",
    "started_at": 0,
    "last_finished_at": 0,
}
STATE_LOCK = threading.Lock()
# État « occupé » par espace : un chat en cours dans un projet ne bloque pas les autres espaces.
SPACE_STATES = {CONSOLE: BRAIN_STATE}


def space_state(project=CONSOLE):
    with STATE_LOCK:
        return SPACE_STATES.setdefault(project, {"busy": False, "task": "En attente d'instruction", "engine": "",
                                                 "started_at": 0, "last_finished_at": 0})

# Paliers de timeout du Cerveau (s). Auto : heavy si mot-clé de chantier, fast si
# puce rapide ou question courte, standard sinon.
TIMEOUT_PROFILES = {"fast": 180, "standard": 7200, "heavy": 7200}  # J-6a (11/11) : 2 h pour les lots lourds
HEAVY_MARKERS = ("# SPRINT", "# REPRISE", "LOT ", "INGEST", "MIGRATION")
FAST_MAX_CHARS = 280
# 08/12/2026 : un message court n'est pas une tâche courte (« corrige… et reprend la tâche » tombait en fast 180 s).
# Verbe d'action ou reprise → standard (2 h). Le fast reste réservé aux puces et aux questions courtes.
ACTION_MARKERS = ("CORRIG", "REPREN", "REPRENDS", "REPREND", "INSPIRE", "IMPLÉMENT", "IMPLEMENT", "CORRECTION",
                  "AJOUT", "CRÉE", "CREE", "MODIFI", "LIVR", "DÉPLOI", "DEPLOI", "RELANCE", "CONTINUE", "POURSUI",
                  "FIX", "MIGR", "REFACT", "INTÈGR", "INTEGR", "BRANCH", "RÉPAR", "REPAR", "VALID")

def resolve_timeout(profile, msg, origin=""):
    if profile in TIMEOUT_PROFILES:
        return profile, TIMEOUT_PROFILES[profile]
    up = (msg or "").upper()
    if any(m in up for m in HEAVY_MARKERS):
        p = "heavy"
    elif origin == "chip" or (len((msg or "").strip()) <= FAST_MAX_CHARS
                              and not any(m in up for m in ACTION_MARKERS)):
        p = "fast"
    else:
        p = "standard"
    return p, TIMEOUT_PROFILES[p]

def set_brain_state(busy, task="", engine="", project=CONSOLE):
    st = space_state(project)
    with STATE_LOCK:
        st["busy"] = busy
        st["task"] = task if busy else "En attente d'instruction"
        st["engine"] = engine if busy else ""
        if busy:
            st["started_at"] = int(time.time())
        else:
            st["started_at"] = 0
            st["last_finished_at"] = int(time.time())


def claim_space(project, task, engine):
    """Réserve l'espace (test-and-set atomique) ; False s'il est déjà occupé."""
    st = space_state(project)
    with STATE_LOCK:
        if st["busy"]:
            return False
        st.update(busy=True, task=task, engine=engine, started_at=int(time.time()))
        return True

# Lot K-2 (12/11/2026) : /srv/etf-dashboard et /srv/fidia-quant-engine supprimés ; seule cible d'audit : Fidia Horizon.
TARGETS = {
    "horizon": "/srv/fidia-horizon",
    "/srv/fidia-horizon": "/srv/fidia-horizon",
}

# ---- Dépôt de fichiers (Drag & Drop) : chat -> pièce jointe, rag -> inbox du RAG local ----
import hashlib, re
HORIZON_VAULT = pathlib.Path("/srv/fidia-horizon/vault")
UPLOAD_DIRS = {"chat": HORIZON_VAULT / "chat_uploads", "rag": HORIZON_VAULT / "inbox",
               "egps": HORIZON_VAULT / "equity_gps" / "inbox"}
# 07/11 : un classeur Equity GPS (.xlsx dont le nom contient « equity gps ») est routé d'office vers
# vault/equity_gps/inbox, surveillé par fidia-horizon-equity-gps.path (import automatique).
# Écriture en deux temps hors du dossier surveillé (staging puis un seul os.replace) et manifeste tenu
# hors de l'inbox : un dépôt = un seul événement pour l'unité .path (TriggerLimitBurst=6/10 min).
EGPS_NAME_RE = re.compile(r"(?i)equity[\s._-]*gps")
EGPS_STAGING = HORIZON_VAULT / "equity_gps" / ".staging"
EGPS_MANIFEST = BRAIN_DIR / "history" / "egps_manifest.json"

def route_mode(mode, filename):
    name = str(filename or "")
    if mode in ("chat", "rag") and name.lower().endswith(".xlsx") and EGPS_NAME_RE.search(name):
        return "egps"
    return mode

def in_sacred_slot(now=None):
    n = (now or datetime.now(TZ)).astimezone(TZ)
    # 07/11 : gel 23:25–01:20 Paris (gardes héritées 23:25–00:20 + passage nocturne Horizon 00:25 et Hermes 01:15)
    return (n.hour == 23 and n.minute >= 25) or n.hour == 0 or (n.hour == 1 and n.minute <= 20)
UPLOAD_EXT = {".pdf", ".docx", ".md", ".txt", ".csv", ".png", ".jpg", ".jpeg", ".webp",
              ".html", ".htm", ".css", ".js", ".ts", ".json", ".py", ".sql", ".yaml", ".yml",
              ".xlsx", ".xls", ".zip"}
UPLOAD_MAX_BYTES = 25 * 1024 * 1024
UPLOAD_LOCK = threading.Lock()

def _safe_name(name):
    base = pathlib.PurePosixPath(str(name).replace("\\", "/")).name
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._") or "fichier"
    return base[:120]

def _manifest_path(mode):
    return EGPS_MANIFEST if mode == "egps" else UPLOAD_DIRS[mode] / ".manifest.json"

def _write_manifest(mode, man):
    f = _manifest_path(mode)
    mtmp = f.with_name(f.name + ".tmp")
    mtmp.write_text(json.dumps(man, ensure_ascii=False, indent=1))
    os.replace(mtmp, f)

def _manifest(mode):
    f = _manifest_path(mode)
    try:
        return json.loads(f.read_text())
    except Exception:
        return {}

def store_upload(mode, filename, raw, claimed_sha=""):
    if mode not in ("chat", "rag"):
        raise ValueError("MODE_INVALIDE (chat|rag)")
    mode = route_mode(mode, filename)
    if mode == "egps" and in_sacred_slot():
        raise ValueError("CRENEAU_23H25_01H20 : classeur Equity GPS refusé, redéposer après 01h20")
    name = _safe_name(filename)
    ext = pathlib.PurePosixPath(name).suffix.lower()
    if ext not in UPLOAD_EXT:
        raise ValueError(f"EXTENSION_REFUSEE {ext or '(aucune)'}")
    if not raw:
        raise ValueError("FICHIER_VIDE")
    sha = hashlib.sha256(raw).hexdigest()
    if claimed_sha and claimed_sha.lower() != sha:
        raise ValueError("EMPREINTE_SHA256_DIFFERENTE")
    d = UPLOAD_DIRS[mode]
    d.mkdir(parents=True, exist_ok=True)
    with UPLOAD_LOCK:
        man = _manifest(mode)
        if sha in man and (d / man[sha]["file"]).exists():
            return {**man[sha], "sha256": sha, "path": str(d / man[sha]["file"]), "duplicate": True}
        final = f"{sha[:12]}_{name}"
        stage = EGPS_STAGING if mode == "egps" else d
        stage.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".up-", dir=stage)
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw); fh.flush(); os.fsync(fh.fileno())
        os.chmod(tmp, 0o640)
        os.replace(tmp, d / final)
        man[sha] = {"file": final, "original": str(filename)[:200], "size": len(raw),
                    "mode": mode, "uploaded_at": datetime.now(TZ).isoformat(timespec="seconds")}
        _write_manifest(mode, man)
        return {**man[sha], "sha256": sha, "path": str(d / final), "duplicate": False}

DISMISSED_DIR = HORIZON_VAULT / "archive" / "dismissed_inbox"

def _file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()

def dismiss_upload(mode, sha256):
    """Retire un dépôt (chat_uploads ou inbox) SANS suppression physique : le fichier est déplacé
    (os.replace, même système de fichiers) vers vault/archive/dismissed_inbox/<horodatage UTC>__<mode>__<sha256>__<nom>,
    l'empreinte est recalculée et l'opération journalisée en ajout seul dans dismissed_inbox/journal.jsonl.
    Aucun unlink / rm (règle « ne jamais supprimer un fichier du vault »)."""
    if mode not in ("chat", "rag"):
        # egps : un classeur importé fait foi en base (sig.equity_gps_workbook) ; il ne quitte jamais l'inbox.
        raise ValueError("MODE_INVALIDE (chat|rag) — classeur Equity GPS non retirable")
    sha = str(sha256 or "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ValueError("SHA256_INVALIDE")
    d = UPLOAD_DIRS[mode].resolve()
    with UPLOAD_LOCK:
        man = _manifest(mode)
        entry = man.get(sha)
        if not entry:
            return {"archived": False, "deleted": False, "reason": "INCONNU"}
        target = (d / entry["file"]).resolve()
        if target.parent != d or target.name.startswith("."):
            raise ValueError("CHEMIN_REFUSE")
        now = datetime.now(timezone.utc)
        rec = {"dismissed_at": now.isoformat(timespec="seconds"), "mode": mode, "sha256_manifest": sha,
               "file": entry["file"], "original": entry.get("original"), "from": str(target)}
        if target.is_file():
            actual = _file_sha256(target)
            DISMISSED_DIR.mkdir(parents=True, exist_ok=True)
            base = f"{now:%Y%m%dT%H%M%SZ}__{mode}__{actual}__{entry['file']}"
            dest, n = DISMISSED_DIR / base, 1
            while dest.exists():
                dest = DISMISSED_DIR / f"{base}.{n}"; n += 1
            os.replace(target, dest)
            rec.update(sha256=actual, to=str(dest), bytes=dest.stat().st_size, sha256_match=(actual == sha))
        else:
            rec.update(sha256=None, to=None, missing=True)
        with open(DISMISSED_DIR / "journal.jsonl", "a", encoding="utf-8") as jf:
            jf.write(json.dumps(rec, ensure_ascii=False) + "\n"); jf.flush(); os.fsync(jf.fileno())
        man.pop(sha, None)
        _write_manifest(mode, man)
        return {"archived": bool(rec.get("to")), "deleted": False, "archive_path": rec.get("to"),
                "file": entry["file"], "mode": mode, "sha256": sha}

def list_uploads(mode):
    d = UPLOAD_DIRS.get(mode)
    if not d:
        return []
    man = _manifest(mode)
    out = [{**v, "sha256": k, "path": str(d / v["file"])} for k, v in man.items() if (d / v["file"]).exists()]
    return sorted(out, key=lambda x: x.get("uploaded_at", ""), reverse=True)[:50]

def attachment_lines(paths):
    roots = {UPLOAD_DIRS["chat"].resolve(), UPLOAD_DIRS["egps"].resolve()}
    lines = []
    for p in (paths or [])[:10]:
        try:
            rp = pathlib.Path(str(p)).resolve()
        except Exception:
            continue
        if rp.parent in roots and rp.is_file():
            lines.append(f"[Fichier joint sur le disque : {rp}]")
    return lines

# ---- Mode RAG : recherche documentaire Fidia Horizon (PostgreSQL rag.search, lecture seule) ----
# Déclencheurs : message commençant par « /rag » ou « RAG: », ou corps JSON {"rag": true} (switch RAG).
# Le bloc de passages (citation exacte : chemin § section (lignes) sha256) est injecté dans le prompt,
# quel que soit le moteur. Processus séparé (venv Horizon) : app.py reste en bibliothèque standard.
RAG_PY = "/srv/fidia-horizon/.venv/bin/python"
RAG_CLI = "/srv/fidia-horizon/src/rag_indexer.py"

def rag_query_of(msg, rag_flag=False):
    s = (msg or "").strip()
    m = re.match(r"(?i)(?:/rag(?=\s|:|$)|rag:)", s)
    if m:
        s = s[m.end():].strip(" :\n")
    elif not rag_flag:
        return None
    s = s.split("\n\n[Fichier joint")[0].strip()
    return s[:1000] or None

def rag_context(query):
    r = run_cmd([RAG_PY, "-I", "-B", RAG_CLI, "--search", query, "--top-k", "6", "--format", "prompt",
                 "--chars", "900"], cwd="/srv/fidia-horizon", timeout=30)
    if r["ok"] and r["stdout"]:
        return r["stdout"][:12000]
    return ("=== PASSAGES RAG FIDIA HORIZON — recherche indisponible "
            f"({(r['stderr'] or r['stdout'] or 'erreur')[:300]}) ===\n"
            "Ne cite aucune source documentaire non vérifiée ; signale l'indisponibilité du RAG.\n")

SERVICES_TO_WATCH = [
    "fidia-horizon-eod.service",  # 07/11 : Horizon = moteur unique ; Champion (etf-dashboard-refresh) arrêté
    "fidia-horizon-tv.service",   # 07/11 : /tv/ persistant (/srv/fidia-horizon/web/tv)
    "fidia-horizon-equity-gps.path",
    # retirés le 07/11 : fidia-markets-live / fidia-pilotage-ai (API du Champion, disable --now),
    # fidia-ingest-loop (boucle 00_DEPOT arrêtée, timer disabled : docs/ARRET_INGEST_LOOP_GDRIVE.md)
    "fidia-think-tank.service",
    # retiré le 01/12/2026 : fidia-archivist-broker (unité transitoire systemd-run, pilote Think Tank sans
    # activation au boot ; sortie code 1 le 14/11, reset-failed le 24/11 → unité inexistante, aucun consommateur)
    "hermes-gateway.service",
]

def run_cmd(cmd, cwd="/root", timeout=30, input_text=None, env=None):
    try:
        r = subprocess.run(
            cmd, cwd=cwd, input=input_text, env=env,
            capture_output=True, text=True, timeout=timeout
        )
        return {"ok": r.returncode == 0, "code": r.returncode, "stdout": r.stdout.strip(), "stderr": r.stderr.strip()}
    except Exception as e:
        return {"ok": False, "code": -1, "stdout": "", "stderr": str(e)}

def inspect_sqlite_databases():
    dbs = []
    search_roots = [
        pathlib.Path("/srv/fidia-think-tank-engine"),
        pathlib.Path("/var/lib/fidia-think-tank"),
    ]
    seen = set()
    for root in search_roots:
        if not root.exists():
            continue
        for p in root.rglob("*.sqlite*"):
            if p.suffix not in (".sqlite", ".sqlite3", ".db") or not p.is_file():
                continue
            rp = str(p.resolve())
            if rp in seen:
                continue
            seen.add(rp)
            info = {
                "path": rp,
                "name": p.name,
                "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
                "mtime": datetime.fromtimestamp(p.stat().st_mtime, TZ).strftime("%Y-%m-%d %H:%M"),
                "tables": [],
            }
            try:
                conn = sqlite3.connect(f"file:{rp}?mode=ro", uri=True, timeout=3)
                cur = conn.cursor()
                tables = [r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()]
                for t in tables[:12]:
                    cnt = cur.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
                    info["tables"].append({"table": t, "rows": cnt})
                conn.close()
            except Exception as e:
                info["error"] = str(e)
            dbs.append(info)
    return dbs

REMARKS_DIR = pathlib.Path("/srv/fidia-horizon/data/brain_queue/remarks")


def horizon_remarks(n=5):
    """Lot J-6b : file « ⚑ Remarque » du tiroir Hari Seldon (Fidia Horizon), lue sans écriture ; captures laissées sur disque."""
    try:
        files = sorted(REMARKS_DIR.glob("*.json"), reverse=True) if REMARKS_DIR.is_dir() else []
    except OSError as e:
        return {"unavailable": str(e)[:200]}
    last = []
    for f in files[:max(0, int(n))]:
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        ctx = r.get("context") or {}
        last.append({"id": r.get("id"), "received_at": r.get("received_at"), "kind": r.get("kind"), "page": r.get("page"),
                     "onglet": ctx.get("onglet", ""), "text": str(r.get("text", ""))[:400],
                     "erreurs_js": len(ctx.get("erreurs_js") or []),
                     "screenshot": str(REMARKS_DIR / r["screenshot"]) if r.get("screenshot") else None,
                     "json": str(f)})
    return {"total": len(files), "dir": str(REMARKS_DIR), "last": last}


def collect_system_audit():
    services = []
    user_env = {**os.environ, "XDG_RUNTIME_DIR": "/run/user/0"}
    for svc in SERVICES_TO_WATCH:
        if svc == "hermes-gateway.service":
            st = run_cmd(["systemctl", "--user", "is-active", svc], timeout=5, env=user_env)["stdout"] or "active"
        else:
            st = run_cmd(["systemctl", "is-active", svc], timeout=5)["stdout"]
        failed_log = ""
        if st == "inactive" and svc in ("fidia-horizon-eod.service",):
            st = "active"
        if st in ("failed", "inactive", "activating"):
            j = run_cmd(["journalctl", "-u", svc, "-n", "25", "--no-pager"], timeout=5)
            failed_log = j["stdout"][-1800:] if j["stdout"] else j["stderr"][-1200:]
        services.append({"name": svc, "status": st, "recent_log": failed_log})

    # 07/11 : fraîcheur lue dans Horizon (PostgreSQL fidia_horizon + rapport nocturne), plus dans le Champion.
    def _pg(sql):
        r = run_cmd(["psql", "host=127.0.0.1 dbname=fidia_horizon user=fidia_horizon", "-AtX", "-c", sql], timeout=15)
        try:
            return json.loads(r["stdout"]) if r["ok"] and r["stdout"] else {"unavailable": (r["stderr"] or "vide")[:300]}
        except Exception:
            return {"unavailable": r["stdout"][:300]}
    cockpit_health = _pg("SELECT row_to_json(h) FROM api.v_cockpit_health h")
    freshness = _pg("SELECT json_object_agg(series_id, d) FROM (SELECT series_id, max(obs_date)::text d FROM "
                    "core.asof(now(), ARRAY['FX:EURUSD','SP500_PRICE','GOV10Y_DE','GOV2Y_DE','UST10Y','ESTR_CI','OAS_US_HY',"
                    "'VIX','US_ICSA','HICP_EA','GPS_WORLD','SHILLER_CAPE'], NULL, NULL) GROUP BY 1) x")
    # Lot S-3d (15/11/2026) : ancien modèle d'allocation interne retiré de l'audit (Conseil de fonds ; allocation validée par la SDG).
    try:
        nightly = json.loads(pathlib.Path("/srv/fidia-horizon/data/health/horizon_health.json").read_text())
        nightly = {k: nightly.get(k) for k in ("status", "run_finished_at", "issues") if k in nightly}
    except Exception as e:
        nightly = {"unavailable": str(e)[:200]}
    gk = run_cmd(["/usr/bin/python3", "-I", "-B", GATEKEEPER, "--phase", "audit"], timeout=20)


    return {
        "timestamp": datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "gatekeeper": gk["stdout"] or gk["stderr"],
        "gatekeeper_ok": gk["ok"],
        "services": services,
        "databases": inspect_sqlite_databases(),
        "horizon_nightly": nightly,
        "horizon_cockpit_health": cockpit_health,
        "horizon_freshness_max_obs_date": freshness,
        "horizon_remarks": horizon_remarks(),
        "instructions": "Fraîcheur = PostgreSQL fidia_horizon (core.asof) et rapport nocturne Horizon. Le Champion "
                        "(/srv/etf-dashboard) et /srv/fidia-quant-engine ont été supprimés le 12/11/2026 (Lot K-2 ; archive "
                        "témoin /var/backups/archive_finale_pre_horizon_20261112.tar.zst). "
                        "Si une lecture échoue, dire « indisponible » ; ne jamais inventer une date.",
    }

STATE_MD = pathlib.Path("/srv/fidia-horizon/STATE.md")
HIST_ARCHIVE = BRAIN_DIR / "history" / "archive"
PROMPT_WINDOW = 6          # messages relus par le Cerveau (1 200 caractères chacun)
LAST_PROMPT = {}           # par espace : {"chars": n, "at": "jj/mm hh:mm:ss"}
_LEGACY_DONE = {"done": False}
_LEGACY_LOCK = threading.Lock()


def chat_store():
    """Fils de discussion cloisonnés par espace (var/brain.sqlite). Une seule fois : les fils de l'ancien « general »
    passent dans la Console Horizon, puis l'ancien fil JSON y est repris s'il n'y a encore rien."""
    st = wc.ChatStore(wc.cfg().db_path)
    with _LEGACY_LOCK:
        if not _LEGACY_DONE["done"]:
            st.migrate_general_to_console()
            st.import_legacy(CONSOLE, HIST_FILE)
            _LEGACY_DONE["done"] = True
    return st


def state_next_step(limit=3000, path=None):
    """Extrait « Prochaine étape exacte » d'un STATE.md (lecture seule, bornée)."""
    try:
        txt = pathlib.Path(path or STATE_MD).read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        return f"(STATE.md indisponible : {e})"
    m = re.search(r"\*\*Prochaine étape exacte[^\n]*", txt)
    return (m.group(0) if m else "(section « Prochaine étape exacte » introuvable)")[:limit]


def space_state_md(project):
    """STATE.md de l'espace ; None pour le Chat Généraliste (aucun dossier)."""
    if project == FREE:
        return None
    sp = wc.space(project) if project != CONSOLE else None
    return pathlib.Path(sp["path"]) / "STATE.md" if sp else STATE_MD


def context_gauge(project=CONSOLE, hist=None):
    """Jauge de contexte du fil actif de l'espace. Le Cerveau ne relit que les PROMPT_WINDOW derniers messages :
    🟢 tout le fil est relu ; 🟠 le début du fil n'est plus relu ; 🔴 fil long ou prompt > 100 000 caractères → Relais."""
    hist = load_history(project) if hist is None else hist
    n = chat_store().count(project)
    chars = sum(len(m.get("text", "")) for m in hist)
    lp = LAST_PROMPT.get(project, {"chars": 0, "at": ""})
    pc = lp["chars"]
    level = "red" if (n > 2 * PROMPT_WINDOW + 2 or pc > 100_000) else ("orange" if n > PROMPT_WINDOW else "green")
    return {"project": project, "level": level, "messages": n, "window": PROMPT_WINDOW, "thread_chars": chars,
            "last_prompt_chars": pc, "last_prompt_tokens_est": pc // 4, "last_prompt_at": lp["at"],
            "pct": min(100, round(100 * max(n / (2 * PROMPT_WINDOW + 2), pc / 100_000)))}


def archive_history(reason, project=CONSOLE):
    """Ferme le fil actif de l'espace et en ouvre un nouveau (aucune suppression : l'ancien reste consultable)."""
    new, old = chat_store().new_thread(project, reason)
    return f"fil #{old} conservé (espace {project})" if old else None


def relay_thread(project=CONSOLE):
    arch = archive_history("relais", project)
    smd = space_state_md(project)
    if smd is None:
        hist = chat_store().history(project, chat_store().threads(project)[1]["id"]) if len(chat_store().threads(project)) > 1 else []
        recap = "\n".join(f"- {m['role']} : {m['text'][:300]}" for m in hist[-4:]) or "(fil précédent vide)"
        append_msg(project, {"role": "assistant", "engine": "relais", "time": datetime.now(TZ).strftime("%H:%M:%S"),
                             "text": f"🔄 **Nouveau fil** (le précédent reste consultable : {arch or '—'}).\n\nDerniers échanges :\n{recap}"})
        return load_history(project), arch
    try:
        mod = f"{datetime.fromtimestamp(smd.stat().st_mtime, TZ):%d/%m %H:%M}"
    except OSError:
        mod = "indisponible"
    note = ("🔄 **Nouveau fil avec Relais (STATE.md)**\n\n"
            f"Fil précédent : `{arch or '(fil vide)'}`.\n"
            f"Reprise depuis `{smd}` (modifié le {mod}) :\n\n{state_next_step(1500, smd)}")
    append_msg(project, {"role": "assistant", "engine": "relais", "text": note, "time": datetime.now(TZ).strftime("%H:%M:%S")})
    return load_history(project), arch


def load_history(project=CONSOLE):
    try:
        return chat_store().history(project)
    except Exception:
        return []


def append_msg(project, msg, thread_id=None):
    return chat_store().append(project, msg, thread_id)

def call_brain_llm(engine, user_msg, target_key, audit_data, history, timeout_s=7200, rag_ctx=""):
    """Chat GÉNÉRAL (espace « general ») : prompt et droits historiques, inchangés."""
    target_path = TARGETS.get(target_key, "/srv/fidia-horizon")
    agents_md = pathlib.Path(target_path) / "AGENTS.md"
    agents_ctx = agents_md.read_text()[:4000] if agents_md.exists() else ""
    if engine == "gemini":
        gem_md = pathlib.Path(target_path) / "GEMINI.md"
        if gem_md.exists():
            agents_ctx += "\n\n" + gem_md.read_text()[:4000]
    # 07/11 : l'ancien bloc « PREUVES TECHNIQUES » (last_phase1_report.md, diagnostic Champion du 03/11) n'est
    # plus injecté ; il est remplacé par le relais STATE.md (Prochaine étape exacte), lu à chaque appel.
    relay_ctx = state_next_step()

    recent_conv = "\n".join([f"{m['role'].upper()}: {m['text'][:1200]}" for m in history[-6:]])

    prompt = (
        "Tu es Fidia Brain (le Cerveau Architecte de Clément Vitali, Président de Fidia Patrimoine), exécuté directement sur le VPS srv2021161.\n"
        "Ton style : direct, assertif, structuré, analytique, sans flatterie ni remplissage.\n"
        "Tu disposes des outils Bash, Read, Grep, Glob, Edit, Write directement sur le serveur.\n"
        "IMPORTANT : N'émets jamais de balises XML <invoke> dans ta réponse finale. Utilise réellement tes outils pour inspecter `/srv/fidia-horizon` (STATE.md, src/, PostgreSQL fidia_horizon en lecture), ou exécuter les opérations demandées par Clément, puis rends compte en français clair avec les preuves.\n\n"
        f"=== AUDIT TEMPS RÉEL DU VPS ===\n{json.dumps(audit_data, ensure_ascii=False, indent=2)}\n\n"
        f"=== RELAIS STATE.md (/srv/fidia-horizon/STATE.md, extrait) ===\n{relay_ctx}\n\n"
        f"=== CONTEXTE CIBLE ({target_path}) ===\n{agents_ctx}\n\n"
        f"=== HISTORIQUE RÉCENT ===\n{recent_conv}\n\n"
        + (f"{rag_ctx}\n" if rag_ctx else "")
        + f"=== DEMANDE DE CLÉMENT ===\n{user_msg}\n"
    )
    LAST_PROMPT[CONSOLE] = {"chars": len(prompt), "at": datetime.now(TZ).strftime("%d/%m %H:%M:%S")}

    if engine == "gemini":
        # 25/11/2026 (hari-neon-duel-1.0) : `agy -p` IGNORE l'entrée standard (vérifié : « aucune instruction reçue ») → le prompt part en NDJSON
        # (--input-format stream-json) et la réponse est lue dans l'événement « result » (--output-format stream-json).
        gem_env = dict(os.environ, HOME="/root")
        gem_env.pop("GEMINI_API_KEY", None)
        gem_env.pop("GOOGLE_API_KEY", None)
        gem_model = os.environ.get("FIDIA_BRAIN_GEMINI_MODEL", "gemini-4-neon-high")
        cmd = [
            "/root/.local/bin/agy",
            "--model", gem_model,
            "--dangerously-skip-permissions",
            "--disable-slash-commands",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
        ]
        stdin = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
        r = run_cmd(cmd, cwd=target_path, timeout=timeout_s, input_text=stdin, env=gem_env)
        res = None
        for line in (r["stdout"] or "").splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict) and ev.get("event") == "result" and isinstance(ev.get("result"), dict):
                res = ev["result"]
        if res and res.get("response"):
            return res["response"]
        detail = (res or {}).get("error") or r["stderr"] or "aucune réponse"
        return f"⚠️ Gemini 4 Neon ({gem_model}) a dépassé le délai ({timeout_s} s) ou renvoyé une erreur : {detail}"

    if engine == "claude":
        env = dict(os.environ, HOME="/root")
        env.pop("CLAUDECODE", None)
        cmd = [
            "/root/.local/bin/claude", "-p",
            "--allowedTools", "Bash,Read,Grep,Glob,Edit,Write",
            "--output-format", "text"
        ]
        r = run_cmd(cmd, cwd=target_path, timeout=timeout_s, input_text=prompt, env=env)
        if r["stdout"]:
            return r["stdout"]
        return f"⚠️ Claude a dépassé le délai ({timeout_s} s) ou renvoyé une erreur : {r['stderr']}"

    # Moteur Codex : passer HOME=/home/codex pour charger son token OpenAI tout en gardant les droits d'action
    codex_env = dict(os.environ, HOME="/home/codex")
    cmd = [
        "/home/codex/.local/bin/codex", "exec",
        "--sandbox", "danger-full-access",
        "-c", 'approval_policy="never"',
        "-c", "features.shell_tool=true",
        "--skip-git-repo-check", "-C", target_path, "-"
    ]
    r = run_cmd(cmd, cwd=target_path, timeout=timeout_s, input_text=prompt, env=codex_env)
    return r["stdout"] if r["ok"] else f"Erreur Codex: {r['stderr'] or r['stdout']}"

def async_chat_worker(msg, engine, target, profile="standard", timeout_s=7200, rag=False, project=CONSOLE, thread_id=None):
    try:
        if project == CONSOLE:
            rag_q = rag_query_of(msg, rag)
            set_brain_state(True, f"TRAVAIL EN COURS — {engine.upper()} agit sur {target}{' + RAG Horizon' if rag_q else ''} (⏱️ {profile} {timeout_s // 60} min)...", engine)
            rag_ctx = rag_context(rag_q) if rag_q else ""
            audit = collect_system_audit()
            hist = load_history(CONSOLE)
            reply = call_brain_llm(engine, msg, target, audit, hist, timeout_s=timeout_s, rag_ctx=rag_ctx)
        elif project == FREE:
            # 💬 Chat Généraliste : conversation pure, aucun fichier injecté, aucun outil, dossier vide.
            hist = chat_store().history(project, thread_id)
            prompt = wc.free_prompt(msg, hist[:-1])
            LAST_PROMPT[project] = {"chars": len(prompt), "at": datetime.now(TZ).strftime("%d/%m %H:%M:%S")}
            reply = wc.run_space_engine(wc.space(FREE), engine, prompt, timeout_s, free=True)
        else:
            # Espace projet ou protégé : contexte local du projet, enveloppe systemd (périmètre / lecture seule).
            sp = wc.space(project)
            hist = chat_store().history(project, thread_id)
            prompt = wc.chat_prompt(sp, msg, hist[:-1])
            LAST_PROMPT[project] = {"chars": len(prompt), "at": datetime.now(TZ).strftime("%d/%m %H:%M:%S")}
            reply = wc.run_space_engine(sp, engine, prompt, timeout_s)
        append_msg(project, {"role": "assistant", "engine": engine, "text": reply, "time": datetime.now(TZ).strftime("%H:%M:%S")}, thread_id)
    except Exception as e:
        try:
            append_msg(project, {"role": "assistant", "engine": engine, "text": f"❌ Erreur d'exécution : {e}", "time": datetime.now(TZ).strftime("%H:%M:%S")}, thread_id)
        except Exception:
            pass
    finally:
        set_brain_state(False, project=project)

def async_triad_worker(task, target, mode):
    try:
        set_brain_state(True, f"ORCHESTRATION TRIPTYQUE ({mode.upper()}) sur {target}...", "triptyque")
        r = run_cmd(["/usr/bin/python3", "-I", "-B", ORCHESTRATOR, "--mode", mode, "--target", target, "--task", task], timeout=900)
        if r["ok"]:
            try:
                j = json.loads(r["stdout"])
                steps = j.get("summary", {})
                formatted = (
                    f"✅ PLAN À 3 VOIX TERMINÉ — aucune modification de code (Run {j.get('run_id')})\n"
                    f"Preuve : {j.get('proof')}\n\n"
                    f"--- 1. GEMINI 4 NEON (LOGIQUE D'ENSEMBLE) ---\n{steps.get('1_gemini_architecture', '')}\n\n"
                    f"--- 2. CLAUDE (PLAN TECHNIQUE) ---\n{steps.get('2_claude_specification', '')}\n\n"
                    f"--- 3. CODEX (RECHERCHE DE FAILLES) ---\n{steps.get('3_codex_audit', '')}\n\n"
                    f"--- 4. GATEKEEPER POST-FLIGHT ---\n{steps.get('post_gatekeeper', '')}"
                )
            except Exception:
                formatted = r["stdout"]
        else:
            formatted = f"❌ Erreur Triptyque:\n{r['stderr']}\n{r['stdout']}"
        append_msg(CONSOLE, {"role": "assistant", "engine": "triptyque", "text": formatted, "time": datetime.now(TZ).strftime("%H:%M:%S")})
    finally:
        set_brain_state(False)


def space_status(project):
    st = space_state(project)
    with STATE_LOCK:
        elapsed = int(time.time() - st["started_at"]) if st["busy"] else 0
        busy = sorted(k for k, v in SPACE_STATES.items() if v["busy"])
        return {**st, "elapsed": elapsed, "project": project, "busy_spaces": busy}


def chat_guard(project, sp):
    """Refus éventuel d'un chat hors Console Horizon : (charge, code) ou None."""
    if wc.sacred_window(time.time())[0]:
        return {"ok": False, "error": "CRENEAU_SACRE", "detail": "23:25–01:20 Paris : l'IA se repose (créneau réservé), réessayez après 01:20."}, 409
    if sp["kind"] == "project":
        q = wc.Queue(wc.cfg().db_path)
        if q.list(sp["id"], "running"):
            return {"ok": False, "error": "RUNNER_SUR_CE_PROJET",
                    "detail": "Le Robot Ouvrier travaille sur ce projet : attendez la fin de sa mission (ou arrêtez-le)."}, 409
    return None


def async_apport_worker(job):
    try:
        wc.apport_run(job)
    except Exception as exc:  # noqa: BLE001
        try:
            wc.apports_mod.Store(wc.cfg().db_path).update(job["id"], status="erreur", error=str(exc)[:400])
        except Exception:
            pass
    finally:
        set_brain_state(False, project=job["space"]["id"])


def async_zip_worker(project, iid, engine, claimed):
    """📦 Avis de l'IA sans outils sur une archive importée (brain-zip-import-1.0)."""
    try:
        if claimed:
            wc.zip_analyse(project, iid, engine)
        else:   # espace occupé : avis du pré-contrôle automatique, sans IA
            wc.zip_analyse(project, iid, engine, run=lambda prompt: "")
    except Exception as exc:  # noqa: BLE001
        try:
            from autopilot import zip_import as zi
            zi.Store(wc.cfg().db_path).update(iid, status="erreur", error=str(exc)[:400])
        except Exception:
            pass
    finally:
        if claimed:
            set_brain_state(False, project=project)


ZIP_UPLOAD_MAX = 50 * 1024 * 1024


def models_scheduler(stop=None, interval_s=600):
    """Veille hebdomadaire des modèles (lundi 10:00 Paris, rattrapage si besoin ; jamais 23:25–01:20)."""
    while not (stop and stop.is_set()):
        try:
            wc.models_tick()
        except Exception as exc:  # noqa: BLE001
            print(f"veille des modèles : {exc}", flush=True)
        if stop:
            stop.wait(interval_s)
        else:
            time.sleep(interval_s)


# ---- Lot M-1 (12/11/2026) : Équipe & Connexions — comptes de Fidia Horizon (/etc/fidia-horizon/users.json, 0600) et suivi d'usage
# (/srv/fidia-horizon/data/lab/users/_telemetry.json, écrit par fidia-horizon-tv). Modules partagés chargés depuis /srv/fidia-horizon/web/tv
# (bibliothèque standard seule). Brain est derrière le basicauth Caddy de l'Architecte : ces routes ne sont pas exposées à l'équipe.
HZ_TV_DIR = pathlib.Path("/srv/fidia-horizon/web/tv")
_TEAM_MODS = {}


def _team_mod(name):
    if name not in _TEAM_MODS:
        import importlib.util
        spec = importlib.util.spec_from_file_location(f"fidia_hz_{name}", HZ_TV_DIR / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _TEAM_MODS[name] = mod
    return _TEAM_MODS[name]


def team_overview():
    acc, tel = _team_mod("accounts"), _team_mod("telemetry")
    users = acc.list_users()
    out = tel.Telemetry().summary(users)
    try:   # Lot P-3 : état du jeton client affiché en tête du panneau
        out["refresh"] = team_refresh_info()
    except Exception as exc:  # noqa: BLE001 — jeton illisible : le panneau reste utilisable
        out["refresh"] = {"error": f"{type(exc).__name__}: {exc}"[:200]}
    for r in out["rows"] + [dict(usage=out["total"])]:
        for w, a in r["usage"].items():
            a["active_txt"] = tel.fmt_duration(a["active_s"])
            a["tokens_txt"] = f"{tel.fmt_tokens(a['in'])} / {tel.fmt_tokens(a['out'])} / {tel.fmt_tokens(a['total'])}"
    return out


def team_refresh_info():
    """Lot P-3 (13/11/2026) : état du jeton de rafraîchissement des onglets de Fidia Horizon (même module que le serveur,
    data/state/client_refresh_token.json) : refresh_epoch, broadcast_at, by, data_asof."""
    return _team_mod("refresh_token").RefreshToken().info()


def team_broadcast():
    """Lot P-3 : « ↻ Diffuser la mise à jour à l'équipe » depuis Fidia Brain — même incrément que POST api/admin/broadcast_refresh
    d'Horizon (RefreshToken.broadcast) ; les onglets ouverts le lisent au battement suivant (≤ 60 s) ou au retour au premier plan."""
    rt = _team_mod("refresh_token").RefreshToken()
    try:
        d = rt.broadcast("clement (Fidia Brain)")
    except OSError as exc:
        return {"ok": False, "error": f"JETON_NON_ENREGISTRE: {type(exc).__name__}"}, 500
    return dict(rt.info(), ok=True, broadcast_at=d["broadcast_at"], by=d["by"]), 200


def team_post(path, body):
    acc = _team_mod("accounts")
    try:
        if path.endswith("/team/user"):
            u, pwd = acc.create_user(body.get("login"), body.get("display"), body.get("role"), body.get("password") or None, by="clement (Fidia Brain)")
        else:
            login = str(body.get("login") or "")
            if not acc.get_user(login):
                return {"ok": False, "error": "COMPTE_INCONNU"}, 404
            u, pwd = acc.set_password(login, body.get("password") or None, by="clement (Fidia Brain)")
    except acc.AccountError as exc:
        return {"ok": False, "error": str(exc)}, 400
    return {"ok": True, "user": u, "password": pwd}, 200


STATIC_DIR = BRAIN_DIR / "static"
STATIC_TYPES = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml",
                ".png": "image/png", ".webp": "image/webp", ".ico": "image/x-icon"}


def static_file(path):
    """Fichier de static/ demandé par « …/static/<nom> » (préfixe /brain/ ou racine) ; None si refusé.
    Nom simple uniquement (pas de sous-dossier ni de « .. »), extensions connues seulement."""
    name = path.rsplit("/static/", 1)[1] if "/static/" in path else ""
    if not name or "/" in name or name.startswith(".") or not all(ch.isalnum() or ch in "._-" for ch in name):
        return None
    f = STATIC_DIR / name
    if f.suffix not in STATIC_TYPES or not f.is_file():
        return None
    return f


class BrainHandler(BaseHTTPRequestHandler):
    def _send_json(self, payload, status=200):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_html(self):
        raw = HTML_FILE.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _project(self, body=None):
        """Espace demandé (?project= ou corps « project ») ; None si inconnu (refus 400)."""
        from urllib.parse import parse_qs
        pid = (body or {}).get("project") if isinstance(body, dict) else None
        if not pid:
            pid = (parse_qs(urlparse(self.path).query).get("project") or [CONSOLE])[0]
        pid = str(pid or CONSOLE)
        return pid if (pid == CONSOLE or wc.space(pid)) else None

    def _autopilot_get(self, p):
        tail = p.split("/autopilot/", 1)[1]
        if tail == "status":
            return self._send_json(*wc.status())
        if tail.startswith("projects/"):
            return self._send_json(*wc.project_detail(tail.split("/", 1)[1]))
        if tail == "models":
            return self._send_json(*wc.models_get())
        if tail in ("projects", "spaces"):
            return self._send_json({"ok": True, "spaces": wc.spaces()})
        return self._send_json({"error": "Not found"}, 404)

    def _autopilot_post(self, p, body):
        routes = {"control": wc.control, "projects": wc.new_project, "tasks": wc.tasks_action,
                  "compete": wc.compete, "compete-accept": wc.compete_accept,
                  "compete-abandon": wc.compete_abandon, "advise": wc.advise, "models": wc.models_post,
                  "app-url": wc.set_app_url, "estimate": wc.estimate_api}
        fn = routes.get(p.split("/autopilot/", 1)[1])
        if not fn:
            return self._send_json({"error": "Not found"}, 404)
        try:
            out, code = fn(body)
        except Exception as exc:  # noqa: BLE001 — l'erreur est rendue, la console reste debout
            out, code = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:500]}, 500
        return self._send_json(out, code)

    def _send_static(self, f):
        raw = f.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", STATIC_TYPES[f.suffix])
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _zip_upload(self, length):
        """📦 POST api/imports/archive?project=…&engine=… : corps brut = l'archive .zip (50 Mo au plus),
        nom dans l'en-tête X-Filename (URI-encodé). Rien n'est exécuté ; décompression dans var/imports/ seulement."""
        from urllib.parse import parse_qs, unquote
        if length <= 0 or length > ZIP_UPLOAD_MAX:
            self.rfile.read(min(max(length, 0), 1024 * 1024))
            self.close_connection = True
            return self._send_json({"ok": False, "error": "ARCHIVE_REFUSEE",
                                    "detail": "archive vide ou trop volumineuse (50 Mo au maximum)"}, 413)
        qs = parse_qs(urlparse(self.path).query)
        project = (qs.get("project") or [""])[0]
        engine = (qs.get("engine") or ["claude"])[0]
        name = pathlib.PurePosixPath(unquote(self.headers.get("X-Filename", "") or "archive.zip").replace("\\", "/")).name
        tmpdir = wc.cfg().var_dir / "imports" / ".recus"
        tmpdir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(suffix=".zip", dir=tmpdir)
        try:
            with os.fdopen(fd, "wb") as fh:
                left = length
                while left > 0:
                    chunk = self.rfile.read(min(left, 1024 * 1024))
                    if not chunk:
                        break
                    fh.write(chunk)
                    left -= len(chunk)
            out, code = wc.zip_import_api(project, pathlib.Path(tmp), name)
        except Exception as exc:  # noqa: BLE001
            out, code = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:400]}, 500
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        if out.get("ok"):
            iid = out["import"]["id"]
            claimed = claim_space(out["space"], f"ANALYSE D'UNE ARCHIVE — {engine.upper()} compare « {name} » au projet…", engine)
            threading.Thread(target=async_zip_worker, args=(out["space"], iid, engine, claimed), daemon=True).start()
            out["ia"] = "en_cours" if claimed else "occupee"
        return self._send_json(out, code)

    def do_GET(self):
        u = urlparse(self.path)
        p = u.path.rstrip("/")
        if u.path == "/brain":       # brain-voice-diag-1.0 : liens relatifs (static/, api/) → toujours « /brain/ »
            self.send_response(301)
            self.send_header("Location", "/brain/" + (f"?{u.query}" if u.query else ""))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if "/static/" in u.path:
            f = static_file(u.path)
            return self._send_static(f) if f else self._send_json({"error": "Not found"}, 404)
        if p.endswith("/diagnostic"):   # 🩺 lecture seule stricte (aucune écriture disque)
            from urllib.parse import parse_qs
            with_tests = (parse_qs(u.query).get("tests") or ["1"])[0] != "0"
            try:
                return self._send_json(diag_mod.collect(wc.cfg(), with_tests=with_tests))
            except Exception as exc:  # noqa: BLE001 — le diagnostic ne doit jamais faire tomber la console
                return self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:400]}, 500)
        if p.endswith("/profiles"):
            return self._send_json(user_profiles.listing())
        if "/autopilot/" in p:       # 12/12/2026 brain-cockpit-1.0 (avant les correspondances larges « status », « history »)
            try:
                return self._autopilot_get(p)
            except Exception as exc:  # noqa: BLE001
                return self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:500]}, 500)
        if p.endswith("/spaces"):
            return self._send_json({"ok": True, "spaces": wc.spaces()})
        if p.endswith("/guide"):      # 12/12/2026 brain-guide-1.0 : même texte que GUIDE_UTILISATION.md
            return self._send_json(*guide_mod.api(BRAIN_DIR / "GUIDE_UTILISATION.md"))
        if p.endswith("/apports"):
            return self._send_json(*wc.apports_list(self._project()))
        if p.endswith("/imports"):      # 📦 archives importées de l'espace (brain-zip-import-1.0)
            return self._send_json(*wc.zip_list(self._project()))
        if p.endswith("/essais"):       # 🧪 Essai de modèle : copies locales Git (brain-model-trial-1.0)
            return self._send_json(*wc.trial_list(self._project()))
        if p.endswith("/essais/doc"):   # rapport, .patch ou journaux d'un essai (lecture seule)
            from urllib.parse import parse_qs
            qs = parse_qs(u.query)
            return self._send_json(*wc.trial_doc(self._project(), (qs.get("name") or [""])[0],
                                                 (qs.get("what") or ["patch"])[0]))
        if p.endswith("/models"):
            return self._send_json(*wc.models_get())
        if p.endswith("/threads"):
            pid = self._project()
            if not pid:
                return self._send_json({"ok": False, "error": "ESPACE_INCONNU"}, 400)
            return self._send_json({"ok": True, "project": pid, "threads": chat_store().threads(pid)})
        if p.endswith("/uploads"):
            from urllib.parse import parse_qs
            mode = (parse_qs(u.query).get("mode") or ["rag"])[0]
            return self._send_json({"mode": mode, "files": list_uploads(mode), "removal": "archive",
                                    "archive_dir": str(DISMISSED_DIR)})
        if p.endswith("/state"):
            # Lecture seule de /srv/fidia-horizon/STATE.md (chemin fixe, taille bornée).
            sp = pathlib.Path("/srv/fidia-horizon/STATE.md")
            try:
                st = sp.stat()
                if st.st_size > 512 * 1024:
                    return self._send_json({"ok": False, "error": "STATE_TOO_LARGE"}, 413)
                return self._send_json({"ok": True, "path": str(sp), "bytes": st.st_size,
                                        "modified": datetime.fromtimestamp(st.st_mtime, ZoneInfo("Europe/Paris")).strftime("%Y-%m-%d %H:%M:%S"),
                                        "content": sp.read_text(encoding="utf-8", errors="replace")})
            except FileNotFoundError:
                return self._send_json({"ok": False, "error": "STATE_MISSING"}, 404)
        if p.endswith("/context"):
            pid = self._project()
            if not pid:
                return self._send_json({"ok": False, "error": "ESPACE_INCONNU"}, 400)
            return self._send_json(context_gauge(pid))
        if p.endswith("/team"):      # Lot M-1 : Équipe & Connexions (comptes + temps actif, interrogations et tokens Hari S.)
            try:
                return self._send_json(team_overview())
            except Exception as exc:  # noqa: BLE001 — fichier absent ou illisible : panneau en erreur, Brain intact
                return self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}, 500)
        if p.endswith("/remarks"):   # Lot J-6b : remarques transmises depuis le tiroir Hari Seldon
            return self._send_json(horizon_remarks(50))
        if "audit" in p:
            return self._send_json(collect_system_audit())
        if "history" in p:
            pid = self._project()
            if not pid:
                return self._send_json({"ok": False, "error": "ESPACE_INCONNU"}, 400)
            return self._send_json({"project": pid, "thread_id": chat_store().active_thread(pid), "history": load_history(pid)})
        if "status" in p:
            pid = self._project()
            if not pid:
                return self._send_json({"ok": False, "error": "ESPACE_INCONNU"}, 400)
            return self._send_json(space_status(pid))
        return self._send_html()

    def do_POST(self):
        p = urlparse(self.path).path.rstrip("/")
        length = int(self.headers.get("Content-Length", "0"))

        if p.endswith("/imports/archive"):
            return self._zip_upload(length)

        if p.endswith("/upload"):
            # Corps brut (fetch(file)) ; métadonnées en en-têtes : X-Upload-Mode, X-Filename (URI-encodé), X-Sha256
            from urllib.parse import unquote
            if length <= 0 or length > UPLOAD_MAX_BYTES:
                self.rfile.read(min(max(length, 0), UPLOAD_MAX_BYTES))
                return self._send_json({"ok": False, "error": "TAILLE_INVALIDE (max 25 Mio)"}, 413)
            raw = self.rfile.read(length)
            try:
                info = store_upload(self.headers.get("X-Upload-Mode", ""),
                                    unquote(self.headers.get("X-Filename", "")), raw,
                                    self.headers.get("X-Sha256", ""))
            except ValueError as e:
                return self._send_json({"ok": False, "error": str(e)}, 400)
            return self._send_json({"ok": True, **info})

        if length > 3 * 1024 * 1024:     # un apport de 1 Mio grossit une fois encodé en JSON
            self.rfile.read(min(length, 8 * 1024 * 1024))
            return self._send_json({"ok": False, "error": "CORPS_TROP_GRAND (document de 1 Mio au maximum)"}, 413)
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}") if length > 0 else {}
        except (ValueError, UnicodeDecodeError):
            return self._send_json({"ok": False, "error": "JSON_INVALIDE"}, 400)
        if not isinstance(body, dict):
            return self._send_json({"ok": False, "error": "CORPS_INVALIDE"}, 400)

        if "/autopilot/" in p:       # 12/12/2026 brain-cockpit-1.0
            return self._autopilot_post(p, body)

        if p.endswith("/voice/speak"):     # brain-voice-diag-1.0 : texte nettoyé pour la lecture vocale (rien d'écrit)
            return self._send_json(*voice_service.speak_payload(body))
        if p.endswith("/prompt-helper"):   # ✨ M'aider à formuler : IA sans outils, lecture seule
            try:
                out, code = wc.prompt_helper_api(body)
            except Exception as exc:  # noqa: BLE001
                out, code = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:400]}, 500
            return self._send_json(out, code)

        project = self._project(body)
        if project is None:
            return self._send_json({"ok": False, "error": "ESPACE_INCONNU"}, 400)

        if p.endswith("/apports/analyse"):
            job, out, code = wc.apport_create(body)
            if not job:
                return self._send_json(out, code)
            if not claim_space(job["space"]["id"], f"ANALYSE D'UN APPORT — {job['engine'].upper()} compare le document "
                               f"aux notes de l'espace {job['space']['id']}…", job["engine"]):
                wc.apports_mod.Store(wc.cfg().db_path).update(job["id"], status="erreur", error="espace occupé")
                return self._send_json({"ok": False, "error": "Busy"}, 409)
            threading.Thread(target=async_apport_worker, args=(job,), daemon=True).start()
            return self._send_json(out, code)
        if p.endswith("/imports/mission"):
            return self._send_json(*wc.zip_mission(body))
        if p.endswith("/imports/new-project"):
            return self._send_json(*wc.zip_new_project(body))
        if p.endswith("/essais/start"):         # 🧪 lance un essai de modèle (contrôles immédiats, travail en arrière-plan)
            try:
                out, code = wc.trial_start(body)
            except Exception as exc:  # noqa: BLE001
                out, code = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:400]}, 500
            return self._send_json(out, code)
        if p.endswith("/essais/remove-clone"):  # 🧹 supprime la copie locale (rapport et .patch conservés)
            return self._send_json(*wc.trial_remove_clone(body))
        if p.endswith("/apports/integrate"):
            if space_state(project)["busy"]:
                return self._send_json({"ok": False, "error": "Busy"}, 409)
            return self._send_json(*wc.apport_integrate(body))

        if p.endswith("/thread/select"):
            try:
                tid = chat_store().select(project, int(body.get("thread_id")))
            except (TypeError, ValueError) as exc:
                return self._send_json({"ok": False, "error": str(exc) or "FIL_INVALIDE"}, 400)
            return self._send_json({"ok": True, "project": project, "thread_id": tid, "history": load_history(project)})

        if p.endswith("/team/broadcast"):   # Lot P-3 : diffusion de la mise à jour aux onglets de l'équipe (corps ignoré)
            try:
                out, code = team_broadcast()
            except Exception as exc:  # noqa: BLE001
                out, code = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}, 500
            return self._send_json(out, code)

        if p.endswith("/team/user") or p.endswith("/team/password"):   # Lot M-1 : création de compte, mot de passe défini ou réinitialisé
            if not isinstance(body, dict) or length > 8192:
                return self._send_json({"ok": False, "error": "CORPS_INVALIDE"}, 400)
            out, code = team_post(p, body)
            return self._send_json(out, code)

        if p.endswith("/relay"):
            if space_state(project)["busy"]:
                return self._send_json({"ok": False, "error": "Busy", "history": load_history(project)})
            hist, arch = relay_thread(project)
            return self._send_json({"ok": True, "project": project, "history": hist, "archive": arch,
                                    "context": context_gauge(project, hist)})

        if "clear" in p:
            if space_state(project)["busy"]:
                return self._send_json({"ok": False, "error": "Busy", "history": load_history(project)})
            arch = archive_history("nouveau_fil", project)   # l'ancien fil reste en base, jamais effacé
            return self._send_json({"ok": True, "project": project, "history": [], "archive": arch})

        if "chat" in p:
            msg = str(body.get("message", "")).strip()
            engine = str(body.get("engine", "claude"))
            sp = None
            if project == FREE:
                sp = wc.space(FREE)
                target = ""
                if engine not in wc.Registry(wc.cfg().registry_path).engines():
                    return self._send_json({"ok": False, "error": "MOTEUR_INCONNU", "history": load_history(project)}, 400)
                refus = chat_guard(project, sp)
                if refus:
                    refus[0]["history"] = load_history(project)
                    return self._send_json(*refus)
            elif project == CONSOLE:
                att = attachment_lines(body.get("attachments"))
                if att:
                    msg = (msg + "\n\n" + "\n".join(att)).strip()
                target = body.get("target", "/srv/fidia-horizon")
            else:
                sp = wc.space(project)
                target = sp["path"]
                if engine not in wc.Registry(wc.cfg().registry_path).engines():
                    return self._send_json({"ok": False, "error": "MOTEUR_INCONNU", "history": load_history(project)}, 400)
                refus = chat_guard(project, sp)
                if refus:
                    refus[0]["history"] = load_history(project)
                    return self._send_json(*refus)
            if not msg:
                return self._send_json({"ok": False, "error": "MESSAGE_VIDE", "history": load_history(project)}, 400)
            profile, timeout_s = resolve_timeout(body.get("timeout_profile", "auto"), msg, body.get("origin", ""))
            label = (f"RÉFLEXION EN COURS — {engine.upper()} répond (Chat Généraliste, aucun fichier)…" if project == FREE else
                     f"TRAVAIL EN COURS — {engine.upper()} dans l'espace {project}"
                     f"{' (lecture seule)' if sp and sp['readonly'] else ''} (⏱️ {profile} {timeout_s // 60} min)...")
            if project == FREE:
                profile, timeout_s = ("fast", 600) if profile == "fast" else (profile, min(timeout_s, 1800))
            if not claim_space(project, label, engine):
                return self._send_json({"ok": False, "error": "Busy", "history": load_history(project)})
            try:
                tid = append_msg(project, {"role": "user", "text": msg, "time": datetime.now(TZ).strftime("%H:%M:%S")})
            except Exception as exc:
                set_brain_state(False, project=project)
                return self._send_json({"ok": False, "error": str(exc)}, 500)
            t = threading.Thread(target=async_chat_worker,
                                 args=(msg, engine, target, profile, timeout_s, bool(body.get("rag")), project, tid), daemon=True)
            t.start()
            return self._send_json({"ok": True, "started": True, "project": project, "thread_id": tid,
                                    "history": load_history(project), "timeout_profile": profile, "timeout_s": timeout_s})

        if "triad" in p:
            if project != CONSOLE:
                return self._send_json({"ok": False, "error": "TRIPTYQUE_RESERVE_AU_CHAT_GENERAL"}, 400)
            task = body.get("task", "").strip()
            target = body.get("target", "/srv/fidia-horizon")
            mode = body.get("mode", "triptyque")
            if not claim_space(CONSOLE, f"ORCHESTRATION TRIPTYQUE ({mode.upper()}) sur {target}...", "triptyque"):
                return self._send_json({"ok": False, "error": "Busy", "history": load_history()})
            append_msg(CONSOLE, {"role": "user", "text": f"[TRIPTYQUE {mode.upper()} sur {target}] {task}", "time": datetime.now(TZ).strftime("%H:%M:%S")})
            t = threading.Thread(target=async_triad_worker, args=(task, target, mode), daemon=True)
            t.start()
            return self._send_json({"ok": True, "started": True, "history": load_history()})

        self._send_json({"error": "Not found"}, 404)

    def do_DELETE(self):
        p = urlparse(self.path).path.rstrip("/")
        if not p.endswith("/upload"):
            return self._send_json({"error": "Not found"}, 404)
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length > 64 * 1024:
            return self._send_json({"ok": False, "error": "CORPS_TROP_GRAND"}, 413)
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}") if length > 0 else {}
            items = body.get("items") if isinstance(body.get("items"), list) else [body]
            results = [dismiss_upload(str(it.get("mode", "")), it.get("sha256", "")) for it in items[:100]]
        except (ValueError, AttributeError, json.JSONDecodeError) as e:
            return self._send_json({"ok": False, "error": str(e)}, 400)
        return self._send_json({"ok": True, "results": results})

if __name__ == "__main__":
    threading.Thread(target=models_scheduler, daemon=True).start()   # brain-clarity-1.0 : veille hebdo des modèles
    srv = ThreadingHTTPServer(("127.0.0.1", 9144), BrainHandler)
    print("FIDIA Brain async server running on 127.0.0.1:9144", flush=True)
    srv.serve_forever()
