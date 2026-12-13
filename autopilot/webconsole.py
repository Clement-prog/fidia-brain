"""Cockpit multi-projets de la console web Fidia Brain (`brain-cockpit-1.0`, 12/12/2026).

Trois briques, sans HTTP (app.py ne fait que brancher les routes) :
  - les ESPACES de travail : `general` (chat historique de Brain), chaque projet de projects.yaml,
    et les espaces protégés en lecture seule (`fidia-horizon`) ;
  - la mémoire des conversations, CLOISONNÉE par espace (tables chat_* de var/brain.sqlite) ;
  - l'API de l'autopilote (état, projets, tâches, duels, conseiller), qui réutilise les modules
    existants (Registry, Queue, metrics, compete, create_project, cli) sans dupliquer leur logique.

Chaque fonction d'API renvoie (charge utile JSON, code HTTP).
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import sqlite3
import subprocess
import threading
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from . import apports as apports_mod
from . import cli
from . import compete as compete_mod
from . import engines as engines_mod
from . import estimate as estimate_mod
from . import metrics as metrics_mod
from . import models as models_mod
from . import sandbox
from .config import TZ, Config
from .create_project import create_project
from .registry import APP_LABEL_DEFAULT, Registry, RegistryError, clean_app_label, clean_app_url
from .runner import check_isolation, effective_protected, fmt_ts, runner_pid, sacred_window
from .taskqueue import Queue

GENERAL = "general"              # 💬 Chat Généraliste : réflexion libre, aucun fichier, aucun outil
CONSOLE = "horizon-console"      # 🛠️ Console Horizon (historique) : l'ancienne console, droits inchangés
FREE_DIR_NAME = "chat-libre"     # dossier vide (var/chat-libre) où tourne le moteur du Chat Généraliste
COMPETE_UNIT_PREFIX = "fidia-brain-compete"
CONTEXT_FILES = ("PROJECT.md", "STATE.md", "REFERENTIEL_PEDAGOGIQUE.md")
CONTEXT_MAX_CHARS = 12000          # par fichier injecté dans le prompt du chat
DOC_MAX_BYTES = 512 * 1024         # PROJECT.md / STATE.md renvoyés à l'interface
HISTORY_LIMIT = 60                 # messages affichés d'un fil
PROMPT_WINDOW = 6                  # messages relus par le moteur (1 200 caractères chacun)
ENGINE_INFO_TTL_S = 600


def protected_spaces() -> dict:
    """Espaces protégés : consultables et discutables, jamais modifiables (lecture seule physique)."""
    return {
        "fidia-horizon": {"title": "🔒 Fidia Horizon (Lecture seule — Vitrine protégée)",
                          "path": os.environ.get("BRAIN_HORIZON_DIR", "/srv/fidia-horizon")},
    }


def cfg() -> Config:
    c = Config.from_env()
    c.ensure()
    return c


# ====================================================================== espaces
def spaces(c: Config | None = None) -> list[dict]:
    c = c or cfg()
    out = [{"id": GENERAL, "title": "💬 Chat Généraliste (Réflexion libre)", "label": "💬 Chat Généraliste",
            "kind": "general", "readonly": False, "path": "", "allowed_paths": [],
            "help": "Discussion libre sur n'importe quel sujet (idées, patrimoine, questions générales). "
                    "Aucun fichier n'est lu ni modifié.",
            "example": "Ex. : « Aide-moi à structurer une idée d'outil de suivi de rendez-vous clients. »"}]
    try:
        projects = Registry(c.registry_path).projects()
    except RegistryError:
        projects = []
    for p in projects:
        if p.get("self_project"):   # brain-voice-diag-1.0 : Fidia Brain lui-même
            out.append({"id": p["id"], "title": p.get("title") or p["id"], "kind": "project", "readonly": False,
                        "self_project": True, "atelier_readonly": True,
                        "path": str(p["path"]), "allowed_paths": [str(a) for a in p.get("allowed_paths") or []],
                        "status": p.get("status", "active"), "engines": list(p.get("engines") or []),
                        "label": "🧠 " + p["id"],
                        "app_url": p.get("app_url") or "", "app_label": p.get("app_label") or APP_LABEL_DEFAULT,
                        "help": "Le code de Fidia Brain lui-même. L'Atelier y est en lecture seule (on discute, on cadre) ; "
                                "seul le Robot Ouvrier modifie, après tests réussis, puis redémarre la console tout seul.",
                        "example": "Ex. : « Ajoute un bouton 📋 Copier sous chaque réponse » → mission au Robot Ouvrier, "
                                   "cochez ⏳ Tâche longue si l'estimation dépasse 30 min."})
            continue
        out.append({"id": p["id"], "title": p.get("title") or p["id"], "kind": "project", "readonly": False,
                    "path": str(p["path"]), "allowed_paths": [str(a) for a in p.get("allowed_paths") or []],
                    "status": p.get("status", "active"), "engines": list(p.get("engines") or []),
                    "label": "📁 " + p["id"],
                    "app_url": p.get("app_url") or "", "app_label": p.get("app_label") or APP_LABEL_DEFAULT,
                    "help": f"Projet isolé : l'IA n'écrit que dans {', '.join(str(a) for a in p.get('allowed_paths') or [p['path']])}.",
                    "example": "Ex. : « Ajoute un écran de score » → testez dans l'Atelier, puis envoyez la mission au Robot Ouvrier."})
    for sid, s in protected_spaces().items():
        out.append({"id": sid, "title": s["title"], "label": "🔒 Fidia Horizon", "kind": "protected", "readonly": True,
                    "path": s["path"], "allowed_paths": [],
                    "help": "Consultation et analyse uniquement : zéro modification possible (disque verrouillé).",
                    "example": "Ex. : « Explique-moi comment est calculé le Radar QVM. »"})
    out.append({"id": CONSOLE, "title": "🛠️ Console Horizon (historique)", "label": "🛠️ Console Horizon",
                "kind": "console", "readonly": False, "path": "/srv/fidia-horizon", "allowed_paths": [],
                "help": "L'ancienne console de Brain, inchangée : radar, fichiers joints, recherche documentaire, "
                        "plan à 3 voix, et une IA qui peut agir sur Fidia Horizon.",
                "example": "Ex. : « Contrôle le dernier passage nocturne d'Horizon. »"})
    return out


def space(project_id: str, c: Config | None = None) -> dict | None:
    pid = str(project_id or GENERAL)
    return next((s for s in spaces(c) if s["id"] == pid), None)


def read_doc(path: Path, limit: int) -> str | None:
    try:
        if not path.is_file():
            return None
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return None


def project_context(sp: dict) -> str:
    """Contexte local injecté dans le prompt du chat d'un espace (fichiers absents ignorés)."""
    parts = []
    for name in CONTEXT_FILES:
        txt = read_doc(Path(sp["path"]) / name, CONTEXT_MAX_CHARS)
        if txt:
            parts.append(f"=== {name} ({sp['path']}/{name}, extrait) ===\n{txt}")
    return "\n\n".join(parts)


def chat_prompt(sp: dict, user_msg: str, history: list[dict]) -> str:
    """Prompt d'un chat d'espace projet ou protégé (le chat général garde son prompt historique d'app.py)."""
    if sp.get("atelier_readonly"):
        rules = (f"ATELIER EN LECTURE SEULE : {sp['path']} est le code de Fidia Brain lui-même. Tu lis, expliques, "
                 "cadres et proposes une mission précise pour le Robot Ouvrier ; tu ne modifies AUCUN fichier "
                 "(le disque est verrouillé ici). Seul le Robot Ouvrier modifie Brain, après tests réussis.")
    elif sp["readonly"]:
        rules = (f"MODE LECTURE SEULE : {sp['path']} est un dépôt protégé. Tu peux lire, chercher, expliquer et "
                 "proposer ; tu ne modifies, ne crées et ne supprimes AUCUN fichier, ne fais aucun commit et "
                 "n'écris dans aucune base. Le disque est de toute façon verrouillé en lecture seule.")
    else:
        allowed = "\n".join(f"  - {a}" for a in sp["allowed_paths"]) or f"  - {sp['path']}"
        rules = ("PÉRIMÈTRE D'ÉCRITURE STRICT — tu n'écris QUE sous :\n" + allowed + "\n"
                 "N'interviens jamais dans /srv/fidia-horizon, /srv/fidia-brain ni aucun autre projet ou service. "
                 "Ne fais aucun commit et ne change pas de branche (l'autopilote commite après vérification). "
                 "Si tu modifies le projet, mets à jour son STATE.md.")
    recent = "\n".join(f"{m['role'].upper()}: {m['text'][:1200]}" for m in history[-PROMPT_WINDOW:])
    ctx = project_context(sp) or "(aucun fichier de contexte trouvé)"
    return (
        f"Tu es Fidia Brain, dans l'espace de travail « {sp['title']} » (identifiant {sp['id']}), dossier {sp['path']}.\n"
        "Cet espace est cloisonné : ne mélange jamais son contexte avec celui d'un autre projet.\n"
        "Style : direct, structuré, en français clair, sans flatterie. Rends compte avec des preuves.\n"
        f"{rules}\n\n{ctx}\n\n"
        f"=== HISTORIQUE RÉCENT DE CET ESPACE ===\n{recent or '(nouveau fil)'}\n\n"
        f"=== DEMANDE DE CLÉMENT ===\n{user_msg}\n"
    )


def chat_execution(sp: dict, engine: str, c: Config | None = None) -> dict:
    """Paramètres d'exécution d'un moteur pour un espace non général.

    Projet : écriture limitée à ses allowed_paths (isolement vérifié), .git verrouillé.
    Protégé : AUCUN chemin du dépôt n'est ouvert en écriture (seuls les dossiers internes du moteur).
    """
    c = c or cfg()
    reg = Registry(c.registry_path)
    spec = reg.engines().get(engine)
    if not spec:
        raise ValueError(f"moteur inconnu : {engine}")
    protected = reg.protected_paths()
    if sp["kind"] == "project":
        project = reg.get(sp["id"])
        protected = effective_protected(project, protected)
        pdir, allowed = check_isolation(project, protected)
        cwd, writable, readonly = str(pdir), list(allowed), [str(pdir / ".git")]
        use_sandbox = bool(project.get("sandbox", True))
        memory = str(project.get("memory_max", "2500M"))
        if project.get("self_project"):      # Atelier de Brain : lecture seule physique, enveloppe obligatoire
            writable, readonly, use_sandbox = [], [str(pdir)], True
    elif sp["kind"] == "protected":
        cwd, writable, readonly = sp["path"], [], [sp["path"]]
        defaults = reg.load().get("defaults", {})
        use_sandbox = True            # lecture seule physique : jamais sans enveloppe
        memory = str(defaults.get("memory_max", "2500M"))
    else:
        raise ValueError("le chat général s'exécute par app.py")
    cmd, env, internal = engines_mod.build(spec, cwd)
    for w in writable:
        if any(_overlaps(w, p) for p in protected):
            raise ValueError(f"chemin protégé dans le périmètre d'écriture : {w}")
    return {"spec": spec, "cmd": cmd, "env": env, "cwd": cwd, "writable": writable + internal,
            "project_writable": writable, "readonly": readonly, "sandbox": use_sandbox, "memory_max": memory,
            "unset": engines_mod.unset_env(spec)}


def notools_cmd(kind: str, cmd: list[str]) -> list[str]:
    """Commande sans outils d'action : Claude sans aucun outil, Codex en bac à sable lecture seule."""
    cmd = list(cmd)
    if kind == "claude":
        for flag in ("--allowedTools", "--allowed-tools"):
            while flag in cmd:
                i = cmd.index(flag)
                del cmd[i:i + 2]
        cmd += ["--tools", ""]
    elif kind == "codex":
        if "--sandbox" in cmd:
            cmd[cmd.index("--sandbox") + 1] = "read-only"
        else:
            cmd[2:2] = ["--sandbox", "read-only"]
    return cmd


def free_execution(engine: str, c: Config | None = None, model: str | None = None,
                   extra_env: dict | None = None) -> dict:
    """Chat Généraliste et analyses d'apports : dossier vide, AUCUN dossier ouvert en écriture hors dossiers
    internes du moteur, enveloppe obligatoire, outils d'action retirés.
    model : modèle choisi pour cet appel (moteurs dont la commande porte {model}) ; extra_env : clé dédiée d'un
    profil utilisateur (user_profiles.engine_env), vide pour Clément (clés du serveur)."""
    c = c or cfg()
    reg = Registry(c.registry_path)
    spec = reg.engines().get(engine)
    if not spec:
        raise ValueError(f"moteur inconnu : {engine}")
    if model and any("{model}" in str(a) for a in spec.get("cmd") or []):
        spec = dict(spec, model=model)
    if extra_env:
        spec = dict(spec, env={**(spec.get("env") or {}), **extra_env},
                    unset_env=[k for k in (spec.get("unset_env") or []) if k not in extra_env])
    d = c.var_dir / FREE_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    cmd, env, internal = engines_mod.build(spec, d)
    cmd = notools_cmd(models_mod.kind_of(engine, spec), cmd)
    memory = str(reg.load().get("defaults", {}).get("memory_max", "2500M"))
    return {"spec": spec, "cmd": cmd, "env": env, "cwd": str(d), "writable": list(internal),
            "project_writable": [], "readonly": [str(d)], "sandbox": True, "memory_max": memory,
            "unset": engines_mod.unset_env(spec)}


def free_prompt(user_msg: str, history: list[dict]) -> str:
    recent = "\n".join(f"{m['role'].upper()}: {m['text'][:1500]}" for m in history[-PROMPT_WINDOW:])
    return ("Tu es l'interlocuteur de réflexion de Clément Vitali (Président de Fidia Patrimoine, conseil en "
            "investissement). Conversation libre : idées, patrimoine, économie, organisation, questions générales.\n"
            "Réponds en français, de façon claire, structurée et concise (titres courts, listes, un exemple concret "
            "si utile). Tu n'as accès à aucun fichier et tu n'exécutes aucune commande : réponds avec tes "
            "connaissances et dis-le quand une information peut être datée.\n\n"
            f"=== CONVERSATION EN COURS ===\n{recent or '(début de conversation)'}\n\n"
            f"=== MESSAGE DE CLÉMENT ===\n{user_msg}\n")


def _overlaps(a, b) -> bool:
    from .registry import is_within
    return is_within(a, b) or is_within(b, a)


def run_space_engine(sp: dict, engine: str, prompt: str, timeout_s: int, c: Config | None = None,
                     run=sandbox.run, free: bool = False, model: str | None = None,
                     extra_env: dict | None = None) -> str:
    """Exécute le moteur pour un espace. free=True (Chat Généraliste, analyses) : sans outils ni dossier."""
    ex = (free_execution(engine, c, model=model, extra_env=extra_env) if (free or sp["kind"] == "general")
          else chat_execution(sp, engine, c))
    r = run(ex["cmd"], cwd=ex["cwd"], env=ex["env"], stdin_text=engines_mod.encode_prompt(ex["spec"], prompt),
            timeout=timeout_s, sandbox=ex["sandbox"], writable=ex["writable"], readonly=ex["readonly"],
            memory_max=ex["memory_max"], unset=ex["unset"])
    text, failed = engines_mod.decode_output(ex["spec"], r.output)
    if r.timed_out:
        return f"⚠️ {engine} a dépassé le délai ({timeout_s} s).\n{text[-2000:]}"
    if r.exit_code != 0 or failed:
        return f"⚠️ {engine} a renvoyé une erreur (code {r.exit_code}) :\n{text[-3000:]}"
    return text.strip() or "(réponse vide)"


# ====================================================================== conversations cloisonnées
CHAT_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_threads(
  id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL, title TEXT, created_at REAL, closed_reason TEXT
);
CREATE INDEX IF NOT EXISTS chat_threads_p ON chat_threads(project_id, id);
CREATE TABLE IF NOT EXISTS chat_messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id INTEGER NOT NULL, project_id TEXT NOT NULL,
  role TEXT NOT NULL, engine TEXT, text TEXT NOT NULL, time TEXT, at REAL
);
CREATE INDEX IF NOT EXISTS chat_messages_t ON chat_messages(project_id, thread_id, id);
CREATE TABLE IF NOT EXISTS chat_active(project_id TEXT PRIMARY KEY, thread_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS chat_meta(key TEXT PRIMARY KEY, value TEXT);
"""


class ThreadMismatch(ValueError):
    """Un fil n'appartient pas à l'espace demandé : refus (cloisonnement)."""


class ChatStore:
    """Fils de discussion par espace. Toute requête est filtrée par project_id ; un fil d'un autre
    espace est refusé. Rien n'est jamais supprimé : « Nouveau fil » ferme l'ancien et en ouvre un."""

    _lock = threading.Lock()

    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(CHAT_SCHEMA)

    def _conn(self):
        c = sqlite3.connect(self.db_path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        return c

    def _new_thread(self, c, pid, title=None) -> int:
        cur = c.execute("INSERT INTO chat_threads(project_id,title,created_at) VALUES(?,?,?)",
                        (pid, title, time.time()))
        tid = cur.lastrowid
        c.execute("INSERT INTO chat_active(project_id,thread_id) VALUES(?,?) ON CONFLICT(project_id)"
                  " DO UPDATE SET thread_id=excluded.thread_id", (pid, tid))
        return tid

    def active_thread(self, pid: str) -> int:
        with self._lock, self._conn() as c:
            r = c.execute("SELECT thread_id FROM chat_active WHERE project_id=?", (pid,)).fetchone()
            return r["thread_id"] if r else self._new_thread(c, pid)

    def has_threads(self, pid: str) -> bool:
        with self._conn() as c:
            return c.execute("SELECT 1 FROM chat_threads WHERE project_id=? LIMIT 1", (pid,)).fetchone() is not None

    def _check(self, c, pid, tid) -> None:
        r = c.execute("SELECT project_id FROM chat_threads WHERE id=?", (tid,)).fetchone()
        if not r or r["project_id"] != pid:
            raise ThreadMismatch(f"le fil #{tid} n'appartient pas à l'espace « {pid} »")

    def append(self, pid: str, msg: dict, thread_id: int | None = None) -> int:
        tid = thread_id or self.active_thread(pid)
        with self._lock, self._conn() as c:
            self._check(c, pid, tid)
            c.execute("INSERT INTO chat_messages(thread_id,project_id,role,engine,text,time,at) VALUES(?,?,?,?,?,?,?)",
                      (tid, pid, msg.get("role", "user"), msg.get("engine"), str(msg.get("text", "")),
                       msg.get("time") or datetime.now(TZ).strftime("%H:%M:%S"), time.time()))
            if msg.get("role") == "user":
                c.execute("UPDATE chat_threads SET title=COALESCE(title, ?) WHERE id=?",
                          (str(msg.get("text", ""))[:80], tid))
        return tid

    def history(self, pid: str, thread_id: int | None = None, limit: int = HISTORY_LIMIT) -> list[dict]:
        tid = thread_id or self.active_thread(pid)
        with self._conn() as c:
            self._check(c, pid, tid)
            rows = c.execute("SELECT role,engine,text,time FROM chat_messages WHERE project_id=? AND thread_id=?"
                             " ORDER BY id DESC LIMIT ?", (pid, tid, limit)).fetchall()
        return [{k: r[k] for k in ("role", "engine", "text", "time") if r[k] is not None} for r in reversed(rows)]

    def count(self, pid: str, thread_id: int | None = None) -> int:
        tid = thread_id or self.active_thread(pid)
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM chat_messages WHERE project_id=? AND thread_id=?",
                             (pid, tid)).fetchone()[0]

    def new_thread(self, pid: str, reason: str = "nouveau_fil") -> tuple[int, int | None]:
        with self._lock, self._conn() as c:
            r = c.execute("SELECT thread_id FROM chat_active WHERE project_id=?", (pid,)).fetchone()
            old = r["thread_id"] if r else None
            if old:
                c.execute("UPDATE chat_threads SET closed_reason=? WHERE id=?", (reason, old))
            return self._new_thread(c, pid), old

    def select(self, pid: str, tid: int) -> int:
        with self._lock, self._conn() as c:
            self._check(c, pid, int(tid))
            c.execute("INSERT INTO chat_active(project_id,thread_id) VALUES(?,?) ON CONFLICT(project_id)"
                      " DO UPDATE SET thread_id=excluded.thread_id", (pid, int(tid)))
        return int(tid)

    def threads(self, pid: str, limit: int = 30) -> list[dict]:
        active = self.active_thread(pid)
        with self._conn() as c:
            rows = c.execute(
                "SELECT t.id, t.title, t.created_at, t.closed_reason, COUNT(m.id) n FROM chat_threads t"
                " LEFT JOIN chat_messages m ON m.thread_id=t.id AND m.project_id=t.project_id"
                " WHERE t.project_id=? GROUP BY t.id ORDER BY t.id DESC LIMIT ?", (pid, limit)).fetchall()
        return [{"id": r["id"], "title": r["title"] or "(fil vide)", "messages": r["n"], "active": r["id"] == active,
                 "created": datetime.fromtimestamp(r["created_at"] or 0, TZ).strftime("%d/%m %H:%M"),
                 "closed_reason": r["closed_reason"]} for r in rows]

    def migrate_general_to_console(self) -> int:
        """brain-clarity-1.0 : les fils de l'ancien espace « general » (console Horizon) passent, une seule fois,
        dans l'espace « horizon-console » ; « general » devient le Chat Généraliste, vierge."""
        with self._lock, self._conn() as c:
            if c.execute("SELECT 1 FROM chat_meta WHERE key='general_vers_console'").fetchone():
                return 0
            n = c.execute("UPDATE chat_threads SET project_id=? WHERE project_id=?", (CONSOLE, GENERAL)).rowcount
            c.execute("UPDATE chat_messages SET project_id=? WHERE project_id=?", (CONSOLE, GENERAL))
            c.execute("UPDATE chat_active SET project_id=? WHERE project_id=?", (CONSOLE, GENERAL))
            c.execute("INSERT INTO chat_meta(key,value) VALUES('general_vers_console', ?)", (str(time.time()),))
            return n

    def import_legacy(self, pid: str, hist_file: Path) -> int:
        """Reprend une seule fois l'ancien fil JSON (history/chat_history.json) ; le fichier reste en place."""
        if self.has_threads(pid) or not Path(hist_file).is_file():
            return 0
        try:
            hist = json.loads(Path(hist_file).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0
        tid = self.active_thread(pid)
        n = 0
        for m in hist if isinstance(hist, list) else []:
            if isinstance(m, dict) and m.get("text") is not None:
                self.append(pid, m, tid)
                n += 1
        return n


# ====================================================================== autopilote : lecture
_ENGINE_CACHE: dict = {"at": 0.0, "data": None}


def unit_active(unit: str) -> bool:
    return subprocess.run(["systemctl", "is-active", "--quiet", unit], capture_output=True).returncode == 0


def engines_state(c: Config, q: Queue) -> list[dict]:
    """Équivalent de `./brain check-engines` sans ping (versions mises en cache 10 min)."""
    specs = Registry(c.registry_path).engines()
    now = time.time()
    if not _ENGINE_CACHE["data"] or now - _ENGINE_CACHE["at"] > ENGINE_INFO_TTL_S \
            or set(_ENGINE_CACHE["data"]) != set(specs):
        _ENGINE_CACHE.update(at=now, data={n: engines_mod.info(n, s) for n, s in specs.items()})
    out = []
    for name in specs:
        inf = _ENGINE_CACHE["data"][name]
        lim = q.engine_limit(name)
        limited = bool(lim and lim.resume_at > now)
        ms = (models_mod.load_status(c).get("engines") or {}).get(name) or {}
        out.append({"name": name, "installed": inf.installed, "version": inf.version, "model": inf.model,
                    "active_model": ms.get("active") or inf.model, "recommended": ms.get("recommended"),
                    "recommended_why": ms.get("recommended_why"),
                    "state": "non installé" if not inf.installed else ("quota" if limited else "prêt"),
                    "resume_at": lim.resume_at if limited else None,
                    "resume_txt": fmt_ts(lim.resume_at) if limited else None,
                    "reason": (lim.reason[:200] if limited else None)})
    return out


def metrics_summary(c: Config) -> dict:
    runs = metrics_mod.Metrics(c.metrics_path).runs()
    per = {}
    for e, s in metrics_mod.stats(runs).items():
        d = asdict(s)
        d.pop("durations", None)
        d["median_s"] = s.median_s
        per[e] = d
    return {"runs": len(runs), "engines": per, "last": runs[-10:]}


def task_dict(t) -> dict:
    d = asdict(t)
    d["status_fr"] = cli.STATUS_FR.get(t.status, t.status)
    d["updated_txt"] = fmt_ts(t.updated_at)
    d["last_error"] = (t.last_error or "")[-1500:] or None
    return d


def compete_running(c: Config, q: Queue, project_id: str | None = None) -> list[dict]:
    """Duels lancés depuis la console (unité systemd transitoire) ; marqueur effacé quand l'unité s'arrête."""
    out = []
    with q._conn() as conn:
        rows = conn.execute("SELECT key, value FROM kv WHERE key LIKE 'compete_running:%'").fetchall()
    for r in rows:
        _, pid, tid = r["key"].split(":", 2)
        if project_id and pid != project_id:
            continue
        info = json.loads(r["value"])
        if unit_active(info["unit"]):
            out.append({"project_id": pid, "task_id": int(tid), **info, "started_txt": fmt_ts(info.get("started_at"))})
        else:
            q.kv_set(r["key"], None)
    return out


def duels(c: Config, project_id: str) -> list[dict]:
    out = []
    if not c.compete_dir.is_dir():
        return out
    for f in sorted(c.compete_dir.glob(f"{project_id}-t*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        m = re.fullmatch(rf"{re.escape(project_id)}-t(\d+)(?:\.(accepte|abandonne))?\.json", f.name)
        if not m:
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        d["state"] = {"accepte": "acceptée", "abandonne": "abandonnée"}.get(m.group(2), "à valider")
        d["at_txt"] = fmt_ts(d.get("at"))
        out.append(d)
    return out[:20]


def compete_log(c: Config, project_id: str, task_id: int) -> str | None:
    p = c.logs_dir / f"compete-{project_id}-t{task_id}.log"
    txt = read_doc(p, 2_000_000)
    return txt[-6000:] if txt else None


def alerts(c: Config, q: Queue) -> dict:
    txt = read_doc(c.alerts_path, 2_000_000) or ""
    return {"path": str(c.alerts_path), "tail": txt[-5000:],
            "recent": [{"at": fmt_ts(e["at"]), "project_id": e["project_id"], "task_id": e["task_id"],
                        "message": (e["message"] or "")[:400]} for e in q.events(8, kind="alert")]}


def status() -> tuple[dict, int]:
    c = cfg()
    q = Queue(c.db_path)
    now = time.time()
    pid = runner_pid(c.lock_path)
    inside, until_end, _ = sacred_window(now)
    pause = float(q.kv_get("pause_until", 0) or 0)
    running = [task_dict(t) for t in q.list(status="running")]
    activity = q.kv_get("runner_activity", "—")
    if pid and pause > now:
        state = "pause_quota"
    elif pid:
        state = "actif"
    else:
        state = "arrêté"
    projects = []
    for sp in spaces(c):
        if sp["kind"] in ("general", "console"):
            continue
        entry = dict(sp)
        if sp["kind"] == "project":
            entry["counts"] = q.counts(sp["id"])
            entry["tasks"] = [task_dict(t) for t in q.list(sp["id"])][-50:]
        projects.append(entry)
    return {
        "runner": {"state": state, "pid": pid, "stop_requested": bool(pid and c.stop_path.exists()),
                   "activity": activity, "pause_until": pause if pause > now else None,
                   "pause_until_txt": fmt_ts(pause) if pause > now else None,
                   "current_tasks": running,
                   "sacred": {"inside": inside, "ends_in_min": int(until_end // 60) if inside else 0}},
        "alerts": alerts(c, q),
        "engines": engines_state(c, q),
        "metrics": metrics_summary(c),
        "models": models_view(c),
        "projects": projects,
        "competitions": compete_running(c, q),
        "events": [{"at": fmt_ts(e["at"]), "project_id": e["project_id"], "kind": e["kind"],
                    "message": (e["message"] or "").splitlines()[0][:200] if e["message"] else ""}
                   for e in q.events(12)],
    }, 200


def project_detail(project_id: str) -> tuple[dict, int]:
    c = cfg()
    sp = space(project_id, c)
    if not sp or sp["kind"] in ("general", "console"):
        return {"ok": False, "error": "ESPACE_INCONNU"}, 404
    q = Queue(c.db_path)
    d = dict(sp)
    d["mode"] = "lecture seule" if sp["readonly"] else "écriture limitée au périmètre"
    for name, key in (("PROJECT.md", "project_md"), ("STATE.md", "state_md"),
                      ("REFERENTIEL_PEDAGOGIQUE.md", "referentiel_md")):
        d[key] = read_doc(Path(sp["path"]) / name, DOC_MAX_BYTES)
    if sp["kind"] == "project":
        d["tasks"] = [task_dict(t) for t in q.list(sp["id"])]
        d["counts"] = q.counts(sp["id"])
        d["duels"] = duels(c, sp["id"])
        d["competitions"] = compete_running(c, q, sp["id"])
        for comp in d["competitions"]:
            comp["log_tail"] = compete_log(c, sp["id"], comp["task_id"])
        reg = Registry(c.registry_path).get(sp["id"])
        d["verify_cmd"] = reg.get("verify_cmd")
        d["branch"] = reg.get("branch")
    else:
        d["tasks"], d["counts"], d["duels"], d["competitions"] = [], {}, [], []
    return {"ok": True, **d}, 200


# ====================================================================== autopilote : actions
def _writable_project(c: Config, project_id) -> tuple[dict | None, tuple[dict, int] | None]:
    sp = space(project_id, c)
    if not sp:
        return None, ({"ok": False, "error": "ESPACE_INCONNU"}, 404)
    if sp["readonly"]:
        return None, ({"ok": False, "error": "LECTURE_SEULE",
                       "detail": f"« {sp['id']} » est un dépôt protégé : aucune action d'écriture."}, 403)
    if sp["kind"] != "project":
        return None, ({"ok": False, "error": "ESPACE_SANS_ROBOT",
                       "detail": "Cet espace n'a pas de file de missions : choisissez un projet."}, 400)
    return sp, None


def _capture(fn, ns) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        code = fn(ns) or 0
    return code, buf.getvalue().strip()


def control(body: dict) -> tuple[dict, int]:
    c = cfg()
    action = str(body.get("action") or "")
    project = body.get("project_id") or None
    if action == "start":
        if project:
            sp, err = _writable_project(c, project)
            if err:
                return err
        code, out = _capture(cli.cmd_start, argparse.Namespace(projet=project))
    elif action == "stop":
        code, out = _capture(cli.cmd_stop, argparse.Namespace(maintenant=bool(body.get("now"))))
    else:
        return {"ok": False, "error": "ACTION_INVALIDE (start|stop)"}, 400
    return {"ok": code == 0, "action": action, "project_id": project, "message": out}, (200 if code == 0 else 500)


RESERVED_IDS = {GENERAL, CONSOLE} | set(protected_spaces())


def new_project(body: dict) -> tuple[dict, int]:
    c = cfg()
    pid = str(body.get("project_id") or body.get("id") or "").strip()
    if pid in RESERVED_IDS or pid in protected_spaces():
        return {"ok": False, "error": f"identifiant réservé : {pid}"}, 400
    tasks = body.get("tasks") or []
    if isinstance(tasks, str):
        tasks = [t.strip() for t in tasks.splitlines() if t.strip()]
    engines = body.get("engines")
    if isinstance(engines, str):
        engines = [e.strip() for e in engines.split(",") if e.strip()]
    try:
        info = create_project(c, pid, title=(body.get("title") or None), goal=(body.get("goal") or None),
                              verify_cmd=(body.get("verify_cmd") or None), engines=engines or None,
                              tasks=[str(t)[:500] for t in tasks][:30] or None,
                              app_url=(body.get("app_url") or None), app_label=(body.get("app_label") or None))
    except (RegistryError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}, 400
    except Exception as exc:  # noqa: BLE001 — Git absent, disque…
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:400]}, 500
    seed = str(body.get("seed_text") or "").strip()
    seed_apport = body.get("seed_apport_id")
    if seed or seed_apport:   # « 🚀 Transformer en nouveau projet » : la réflexion d'origine devient le 1er apport
        try:
            st = apports_mod.Store(c.db_path)
            analysis = {"verdict": "nouveau", "verdict_fr": apports_mod.VERDICTS["nouveau"],
                        "resume": "Réflexion d'origine du projet (Chat Généraliste / Atelier).", "plan": "", "mission": ""}
            filename = None
            if seed_apport:      # uniquement un apport du Chat Généraliste (cloisonnement)
                src = st.get(GENERAL, int(seed_apport))
                if not src:
                    raise apports_mod.ApportError("apport d'origine introuvable dans le Chat Généraliste")
                title, seed, filename = src["title"], src["text"], src.get("filename")
                analysis = dict(src.get("analysis") or analysis, mission="")
            else:
                title = body.get("seed_title") or "Réflexion d'origine"
            title, text, filename = apports_mod.validate(title, seed, filename)
            aid = st.add(pid, title, filename, text, None)
            st.update(aid, status="analyse", analysis=json.dumps(analysis, ensure_ascii=False))
            info["seed"] = apports_mod.integrate(c, pid, aid, st)
        except Exception as exc:  # noqa: BLE001 — le projet existe ; seule la note d'origine manque
            info["seed_error"] = str(exc)[:300]
    return {"ok": True, "project": info}, 200


def set_app_url(body: dict) -> tuple[dict, int]:
    """« 🔗 Définir l'URL de l'interface » : enregistre (ou retire, avec une adresse vide) le lien vers l'application
    d'un projet dans projects.yaml. Projets seulement ; jamais Fidia Horizon. Copie du registre gardée dans var/."""
    c = cfg()
    sp, err = _writable_project(c, body.get("project_id") or body.get("project"))
    if err:
        return err
    try:
        url = clean_app_url(body.get("app_url"))
        label = clean_app_label(body.get("app_label"))
    except RegistryError as exc:
        return {"ok": False, "error": str(exc)}, 400
    reg = Registry(c.registry_path)
    backup = c.var_dir / f"projects.yaml.avant-app-url-{datetime.now(TZ):%Y%m%dT%H%M%S}"
    c.var_dir.mkdir(parents=True, exist_ok=True)
    backup.write_bytes(c.registry_path.read_bytes())
    with reg.edit() as data:
        entry = next((p for p in data["projects"] if p.get("id") == sp["id"]), None)
        if entry is None:
            raise RegistryError(f"projet inconnu au registre : {sp['id']}")
        for key, val in (("app_url", url), ("app_label", label)):
            if val:
                entry[key] = val
            else:
                entry.pop(key, None)
    Queue(c.db_path).event("app_url", f"interface : {url or '(retirée)'}", sp["id"])
    p = Registry(c.registry_path).get(sp["id"])
    return {"ok": True, "project_id": sp["id"], "app_url": p["app_url"], "app_label": p["app_label"],
            "backup": str(backup)}, 200


def tasks_action(body: dict) -> tuple[dict, int]:
    c = cfg()
    sp, err = _writable_project(c, body.get("project_id"))
    if err:
        return err
    q = Queue(c.db_path)
    action = str(body.get("action") or "add")
    if action in ("add", "edit"):
        title = str(body.get("title") or "").strip()
        if not title:
            return {"ok": False, "error": "TITRE_VIDE"}, 400
        try:
            prio = int(body.get("priority") or 100)
        except (TypeError, ValueError):
            return {"ok": False, "error": "PRIORITE_INVALIDE"}, 400
        desc = (str(body.get("description") or "").strip() or title)[:20000]
        est, err = _duration_fields(body, f"{title}\n{desc}")
        if err:
            return err
        if action == "add":
            tid = q.add(sp["id"], title[:200], desc, priority=prio, verify_cmd=(body.get("verify_cmd") or None), **est)
            return {"ok": True, "task_id": tid, "estimate": est}, 200
        try:
            tid = int(body.get("task_id"))
        except (TypeError, ValueError):
            return {"ok": False, "error": "TACHE_INVALIDE"}, 400
        t = q.get(tid)
        if not t or t.project_id != sp["id"]:
            return {"ok": False, "error": f"tâche #{tid} introuvable dans « {sp['id']} »"}, 404
        if t.status not in ("pending", "blocked"):
            return {"ok": False, "error": "TACHE_NON_MODIFIABLE",
                    "detail": "Seule une mission en attente ou bloquée peut être modifiée."}, 409
        q.update(tid, title=title[:200], prompt=desc, priority=prio, **est)
        q.event("task_edit", f"#{tid} modifiée depuis la console web", sp["id"], tid)
        return {"ok": True, "task_id": tid, "action": "edit", "estimate": est}, 200
    try:
        tid = int(body.get("task_id"))
    except (TypeError, ValueError):
        return {"ok": False, "error": "TACHE_INVALIDE"}, 400
    t = q.get(tid)
    if not t or t.project_id != sp["id"]:
        return {"ok": False, "error": f"tâche #{tid} introuvable dans « {sp['id']} »"}, 404
    if t.status == "running":
        return {"ok": False, "error": "TACHE_EN_COURS",
                "detail": "La tâche est en cours : arrêtez le runner (ou attendez la fin du cycle)."}, 409
    if action == "retry":
        q.reset_attempts(tid)
        q.event("task_retry", f"#{tid} relancée depuis la console web", sp["id"], tid)
    elif action == "cancel":
        q.set_status(tid, "cancelled")
        q.event("task_cancel", f"#{tid} annulée depuis la console web", sp["id"], tid)
    else:
        return {"ok": False, "error": "ACTION_INVALIDE (add|edit|retry|cancel)"}, 400
    return {"ok": True, "task_id": tid, "action": action}, 200


def _duration_fields(body: dict, text: str) -> tuple[dict, tuple[dict, int] | None]:
    """Durée estimée (tranche choisie, sinon estimation par règles), justification et « ⏳ Tâche longue »."""
    raw = body.get("duration_est")
    tranche = estimate_mod.normalize_tranche(raw) if raw else None
    if raw and not tranche:
        return {}, ({"ok": False, "error": "DUREE_INVALIDE",
                     "detail": "Tranches possibles : " + ", ".join(estimate_mod.TRANCHES)}, 400)
    why = " ".join(str(body.get("duration_why") or "").split())[:400]
    if not tranche:
        auto = estimate_mod.rule_estimate(text)
        tranche, why = auto["tranche"], why or auto["justification"]
    long_task = bool(body.get("long_task"))
    if long_task and tranche not in estimate_mod.LONG_TRANCHES:
        tranche = "30 min"     # « Tâche longue » = au moins la tranche 30 min (délai étendu cohérent)
    return {"duration_est": tranche, "duration_why": why or None, "long_task": long_task}, None


def estimate_api(body: dict, run=None) -> tuple[dict, int]:
    """POST /api/autopilot/estimate : estimation immédiate par règles ; avec ai=true, avis d'une IA sans outils
    (Claude par défaut), repli sur les règles si l'IA ne répond pas. Rien n'est écrit."""
    text = (str(body.get("title") or "") + "\n" + str(body.get("description") or body.get("text") or "")).strip()
    if not text:
        return {"ok": False, "error": "TEXTE_VIDE", "detail": "Décrivez d'abord la mission."}, 400
    rules = estimate_mod.rule_estimate(text)
    out = {"ok": True, "estimate": rules, "rules": rules, "tranches": list(estimate_mod.TRANCHES)}
    if body.get("ai"):
        engine = str(body.get("engine") or "claude")
        c = cfg()
        if engine not in Registry(c.registry_path).engines():
            return {"ok": False, "error": "MOTEUR_INCONNU"}, 400
        sp = space(body.get("project_id") or GENERAL, c) or space(GENERAL, c)
        try:
            raw = run_space_engine(sp, engine, estimate_mod.ai_prompt(text, sp.get("title", "")), 180, c,
                                   free=True, **({"run": run} if run else {}))
        except Exception as exc:  # noqa: BLE001 — l'estimation par règles reste disponible
            raw = f"⚠️ {exc}"
        ai = estimate_mod.parse_ai_estimate(raw)
        out["ai"] = ai
        out["ai_error"] = None if ai else (raw or "")[:300]
        if ai:
            out["estimate"] = ai
    tr = out["estimate"]["tranche"]
    if tr in estimate_mod.LONG_TRANCHES:
        t_eng, _ = estimate_mod.task_timeouts({}, tr, True)
        out["long_timeout_txt"] = estimate_mod.fmt_duration(t_eng)
    return out, 200


def launch_unit(argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True)


def compete(body: dict) -> tuple[dict, int]:
    c = cfg()
    sp, err = _writable_project(c, body.get("project_id"))
    if err:
        return err
    if sp.get("self_project"):
        return {"ok": False, "error": "MATCH_IMPOSSIBLE",
                "detail": "Pas de match entre IA sur Fidia Brain lui-même : lancez une mission simple."}, 400
    q = Queue(c.db_path)
    try:
        tid = int(body.get("task_id"))
    except (TypeError, ValueError):
        return {"ok": False, "error": "TACHE_INVALIDE"}, 400
    t = q.get(tid)
    if not t or t.project_id != sp["id"]:
        return {"ok": False, "error": f"tâche #{tid} introuvable dans « {sp['id']} »"}, 404
    if t.status not in ("pending", "blocked", "review"):
        return {"ok": False, "error": f"tâche au statut « {t.status} » : duel impossible"}, 409
    if runner_pid(c.lock_path):
        return {"ok": False, "error": "RUNNER_ACTIF",
                "detail": "Un seul worker à la fois : arrêtez le runner (ou attendez la fin du duel en cours)."}, 409
    if compete_running(c, q):
        return {"ok": False, "error": "DUEL_EN_COURS"}, 409
    if sacred_window(time.time())[0]:
        return {"ok": False, "error": "CRENEAU_SACRE", "detail": "23:25–01:20 Paris : relancez après 01:20."}, 409
    engines = body.get("engines")
    if isinstance(engines, str):
        engines = [e.strip() for e in engines.split(",") if e.strip()]
    known = Registry(c.registry_path).engines()
    if engines and any(e not in known for e in engines):
        return {"ok": False, "error": "MOTEUR_INCONNU"}, 400
    judge = str(body.get("judge") or "")
    if judge and judge != "grille" and judge not in known:
        return {"ok": False, "error": "ARBITRE_INCONNU"}, 400
    unit = f"{COMPETE_UNIT_PREFIX}-{sp['id']}-t{tid}-{int(time.time())}"
    log = c.logs_dir / f"compete-{sp['id']}-t{tid}.log"
    argv = ["systemd-run", f"--unit={unit}", "--collect", "--quiet",
            "-p", f"WorkingDirectory={c.home}", "-p", f"StandardOutput=append:{log}",
            "-p", f"StandardError=append:{log}", "-E", "LANG=C.UTF-8", "-E", "PYTHONUNBUFFERED=1",
            "-E", f"BRAIN_HOME={c.home}", "-E", f"BRAIN_PROJECTS_ROOT={c.projects_root}",
            "-E", f"BRAIN_REGISTRY={c.registry_path}", "-E", f"BRAIN_VAR={c.var_dir}",
            str(c.home / "brain"), "compete", sp["id"], str(tid)]
    if engines:
        argv += ["--moteurs", ",".join(engines)]
        if len(engines) == 3:
            argv.append("--trois")
    if judge:
        argv += ["--arbitre", judge]
    r = launch_unit(argv)
    if r.returncode != 0:
        return {"ok": False, "error": "LANCEMENT_IMPOSSIBLE", "detail": (r.stderr or r.stdout)[:500]}, 500
    q.kv_set(f"compete_running:{sp['id']}:{tid}",
             json.dumps({"unit": unit, "engines": engines or [], "judge": judge or "auto", "started_at": time.time()}))
    q.event("compete_start", f"#{tid} duel lancé depuis la console web ({unit})", sp["id"], tid)
    return {"ok": True, "unit": unit, "task_id": tid, "log": str(log)}, 200


def compete_accept(body: dict) -> tuple[dict, int]:
    c = cfg()
    sp, err = _writable_project(c, body.get("project_id"))
    if err:
        return err
    try:
        tid = int(body.get("task_id"))
    except (TypeError, ValueError):
        return {"ok": False, "error": "TACHE_INVALIDE"}, 400
    engine = str(body.get("engine") or "")
    try:
        sha = compete_mod.accept(c, sp["id"], tid, engine, keep=bool(body.get("keep")), log=lambda m: None)
    except Exception as exc:  # CompeteError, RunnerBusy
        return {"ok": False, "error": str(exc)[:1500]}, 409
    return {"ok": True, "commit": sha, "engine": engine, "task_id": tid}, 200


def compete_abandon(body: dict) -> tuple[dict, int]:
    c = cfg()
    sp, err = _writable_project(c, body.get("project_id"))
    if err:
        return err
    try:
        tid = int(body.get("task_id"))
        compete_mod.abandon(c, sp["id"], tid)
    except (TypeError, ValueError):
        return {"ok": False, "error": "TACHE_INVALIDE"}, 400
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:1000]}, 409
    return {"ok": True, "task_id": tid}, 200


def advise(body: dict) -> tuple[dict, int]:
    c = cfg()
    text = str(body.get("task") or body.get("title") or "").strip()
    if not text:
        return {"ok": False, "error": "TACHE_VIDE"}, 400
    reg = Registry(c.registry_path)
    names = list(reg.engines())
    pid = body.get("project_id")
    sp = space(pid, c) if pid else None
    if pid and not sp:
        return {"ok": False, "error": "ESPACE_INCONNU"}, 404
    if sp and sp["kind"] == "project":
        names = list(dict.fromkeys(list(reg.get(sp["id"]).get("engines", [])) + names))
    cat = metrics_mod.classify(text)
    adv = metrics_mod.advise(metrics_mod.Metrics(c.metrics_path).runs(), cat, names, cli._unavailable(c, names))
    if adv.duel:
        verdict = f"Duel conseillé : {adv.duel[0]} contre {adv.duel[1]} ({adv.why_duel})."
    elif adv.ranking:
        verdict = f"Moteur conseillé : {adv.ranking[0][0]}."
    else:
        verdict = "Aucun moteur disponible actuellement."
    return {"ok": True, "category": cat, "category_fr": metrics_mod.CATEGORY_FR.get(cat, cat),
            "ranking": [{"engine": e, "score": s, "why": w} for e, s, w in adv.ranking],
            "unavailable": [{"engine": e, "why": w} for e, w in adv.unavailable],
            "duel": list(adv.duel) if adv.duel else None, "why_duel": adv.why_duel, "verdict": verdict}, 200


# ====================================================================== veille des modèles
def models_view(c: Config | None = None) -> dict:
    c = c or cfg()
    st = models_mod.load_status(c)
    return {"checked_txt": st.get("checked_txt"), "next_check_txt": models_mod.fmt(models_mod.next_due(time.time())),
            "with_ping": st.get("with_ping"), "engines": st.get("engines") or {},
            "recommendations": st.get("recommendations") or [], "history": (st.get("history") or [])[-5:]}


MODELS_JOB = {"running": False, "started_at": None, "last_error": None, "last_result": None}
_MODELS_LOCK = threading.Lock()


def start_models_check(do_ping: bool = True, check=None) -> tuple[dict, int]:
    """Vérification en arrière-plan (les mini-tests réels prennent jusqu'à quelques minutes)."""
    if do_ping and sacred_window(time.time())[0]:
        return {"ok": False, "error": "CRENEAU_SACRE", "detail": "23:25–01:20 Paris : vérification après 01:20."}, 409
    with _MODELS_LOCK:
        if MODELS_JOB["running"]:
            return {"ok": True, "running": True, "detail": "vérification déjà en cours"}, 200
        MODELS_JOB.update(running=True, started_at=time.time(), last_error=None)
    c = cfg()
    check = check or (lambda: models_mod.check(c, do_ping=do_ping))

    def job():
        try:
            check()
            MODELS_JOB["last_result"] = "ok"
        except Exception as exc:  # noqa: BLE001
            MODELS_JOB["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
        finally:
            MODELS_JOB["running"] = False
    threading.Thread(target=job, daemon=True).start()
    return {"ok": True, "running": True}, 200


def models_get() -> tuple[dict, int]:
    return {"ok": True, **models_view(), "job": dict(MODELS_JOB)}, 200


def models_post(body: dict) -> tuple[dict, int]:
    action = str(body.get("action") or "check")
    if action == "check":
        return start_models_check(do_ping=not body.get("no_ping"))
    if action == "apply":
        if sacred_window(time.time())[0]:
            return {"ok": False, "error": "CRENEAU_SACRE"}, 409
        try:
            r = models_mod.apply(cfg(), str(body.get("engine") or ""), str(body.get("model") or ""))
        except models_mod.ApplyError as exc:
            return {"ok": False, "error": str(exc)}, 409
        return {"ok": True, **r}, 200
    return {"ok": False, "error": "ACTION_INVALIDE (check|apply)"}, 400


def models_tick(now: float | None = None, start=start_models_check) -> bool:
    """Appelé régulièrement par app.py : lance la vérification hebdomadaire quand elle est due."""
    now = now or time.time()
    if sacred_window(now)[0] or MODELS_JOB["running"]:
        return False
    if not models_mod.is_due(now, models_mod.load_status(cfg()).get("checked_at")):
        return False
    start()
    return True


# ====================================================================== apports (Atelier)
APPORT_SPACES = ("general", "project", "protected")


def apport_space(project_id) -> tuple[dict | None, tuple[dict, int] | None]:
    sp = space(project_id)
    if not sp:
        return None, ({"ok": False, "error": "ESPACE_INCONNU"}, 404)
    if sp["kind"] not in APPORT_SPACES:
        return None, ({"ok": False, "error": "ESPACE_SANS_ATELIER",
                       "detail": "La Console Horizon garde son propre dépôt de fichiers."}, 400)
    return sp, None


def apport_create(body: dict) -> tuple[dict | None, dict, int]:
    """Valide et enregistre la demande d'analyse ; l'analyse elle-même est lancée par app.py en arrière-plan."""
    sp, err = apport_space(body.get("project"))
    if err:
        return None, *err
    engine = str(body.get("engine") or "claude")
    if engine not in Registry(cfg().registry_path).engines():
        return None, {"ok": False, "error": "MOTEUR_INCONNU"}, 400
    if sacred_window(time.time())[0]:
        return None, {"ok": False, "error": "CRENEAU_SACRE", "detail": "23:25–01:20 Paris : analyse après 01:20."}, 409
    try:
        title, text, filename = apports_mod.validate(body.get("title"), body.get("text"), body.get("filename"))
    except apports_mod.ApportError as exc:
        return None, {"ok": False, "error": str(exc)}, exc.code
    aid = apports_mod.Store(cfg().db_path).add(sp["id"], title, filename, text, engine)
    return {"space": sp, "id": aid, "engine": engine}, {"ok": True, "id": aid, "status": "analyse_en_cours"}, 200


def apport_run(job: dict, timeout_s: int = 900, run=None) -> dict:
    c = cfg()
    store = apports_mod.Store(c.db_path)
    sp, engine = job["space"], job["engine"]
    runner = run or (lambda prompt: run_space_engine(sp, engine, prompt, timeout_s, c, free=True))
    return apports_mod.analyse(store, job["id"], sp, runner)


def apports_list(project_id) -> tuple[dict, int]:
    sp, err = apport_space(project_id)
    if err:
        return err
    return {"ok": True, "project": sp["id"], "can_integrate": sp["kind"] == "project",
            "apports": apports_mod.Store(cfg().db_path).list(sp["id"])}, 200


def apport_integrate(body: dict) -> tuple[dict, int]:
    c = cfg()
    sp = space(body.get("project"), c)
    if not sp:
        return {"ok": False, "error": "ESPACE_INCONNU"}, 404
    if sp["readonly"]:
        return {"ok": False, "error": "LECTURE_SEULE",
                "detail": "Fidia Horizon est une vitrine protégée : aucun document ne peut y être ajouté."}, 403
    if sp["kind"] != "project":
        return {"ok": False, "error": "ESPACE_SANS_PROJET",
                "detail": "Pour garder cette idée, utilisez « 🚀 Transformer en nouveau projet »."}, 400
    if sp.get("self_project"):
        return {"ok": False, "error": "LECTURE_SEULE",
                "detail": "Sur Fidia Brain lui-même, l'Atelier ne modifie rien : envoyez l'idée en mission au Robot Ouvrier."}, 403
    try:
        aid = int(body.get("id"))
        r = apports_mod.integrate(c, sp["id"], aid)
    except (TypeError, ValueError) as exc:
        code = getattr(exc, "code", 400)
        return {"ok": False, "error": str(exc) or "APPORT_INVALIDE"}, code
    return {"ok": True, **r}, 200


# ====================================================================== ✨ M'aider à formuler (brain-voice-diag-1.0)
def _profiles():
    import user_profiles  # noqa: PLC0415 — module partagé à la racine de Brain (réutilisable par Oral Trainer)
    return user_profiles


def prompt_helper_api(body: dict, run=None, now: float | None = None) -> tuple[dict, int]:
    """POST /api/prompt-helper : idée brute → prompt clair (modes chat, atelier, mission). Lecture seule : IA sans
    outils dans le dossier vide du Chat Généraliste, aucune écriture, aucune mission créée."""
    from . import prompt_helper as ph  # noqa: PLC0415
    if sacred_window(time.time() if now is None else now)[0]:
        return {"ok": False, "error": "CRENEAU_SACRE",
                "detail": "23:25–01:20 Paris : l'IA se repose (créneau réservé), réessayez après 01:20."}, 409
    mode = str(body.get("mode") or "chat")
    if mode not in ph.MODES:
        return {"ok": False, "error": "MODE_INVALIDE", "detail": "Modes possibles : chat, atelier, mission."}, 400
    up = _profiles()
    try:
        profile = up.resolve(body.get("user"))
        engine = str(body.get("engine") or profile["default_engine"] or "gemini")
        model = up.model_for(profile, engine, body.get("model") or None)
        extra_env = up.engine_env(profile, engine)
    except up.ProfileError as exc:
        return {"ok": False, "error": "PROFIL", "detail": str(exc)}, 403
    c = cfg()
    if engine not in Registry(c.registry_path).engines():
        return {"ok": False, "error": "MOTEUR_INCONNU"}, 400
    sp = space(body.get("project") or GENERAL, c) or space(GENERAL, c)
    ctx = ph.project_excerpt(sp["path"]) if sp["kind"] in ("project", "protected") else ""
    try:
        prompt = ph.build_prompt(mode, body.get("text"), sp["title"], ctx, str(body.get("previous") or ""),
                                 str(body.get("adjust") or ""))
    except ph.HelperError as exc:
        return {"ok": False, "error": "IDEE_VIDE", "detail": str(exc)}, 400
    raw = run_space_engine(sp, engine, prompt, ph.TIMEOUT_S, c, free=True, model=model, extra_env=extra_env or None,
                           **({"run": run} if run else {}))
    if raw.startswith("⚠️"):
        return {"ok": False, "error": "IA_INDISPONIBLE", "detail": raw[:600]}, 502
    out = ph.parse(mode, raw)
    return {"ok": True, "mode": mode, "engine": engine, "model": model or "réglage du serveur",
            "user": up.public(profile)["display"], **out}, 200


# ====================================================================== 📦 import d'archives .zip (brain-zip-import-1.0)
def _zip():
    from . import zip_import  # noqa: PLC0415
    return zip_import


ZIP_SPACES = ("general", "project")


def zip_space(project_id, c: Config | None = None) -> tuple[dict | None, tuple[dict, int] | None]:
    sp = space(project_id, c)
    if not sp:
        return None, ({"ok": False, "error": "ESPACE_INCONNU"}, 404)
    if sp["readonly"]:
        return None, ({"ok": False, "error": "LECTURE_SEULE",
                       "detail": "Fidia Horizon est une vitrine protégée : aucune archive ne peut y être importée."}, 403)
    if sp["kind"] not in ZIP_SPACES:
        return None, ({"ok": False, "error": "ESPACE_SANS_ATELIER",
                       "detail": "Choisissez un projet (ou le Chat Généraliste) pour importer une archive."}, 400)
    return sp, None


def zip_import_api(project_id, zpath: Path, name: str, now: float | None = None) -> tuple[dict, int]:
    """Contrôle + décompression dans var/imports/<projet>/ + inventaire + comparaison (aucune écriture ailleurs)."""
    zi = _zip()
    c = cfg()
    sp, err = zip_space(project_id, c)
    if err:
        return err
    if sacred_window(time.time() if now is None else now)[0]:
        return {"ok": False, "error": "CRENEAU_SACRE", "detail": "23:25–01:20 Paris : import après 01:20."}, 409
    pdir = Path(sp["path"]) if sp["kind"] == "project" else None
    try:
        row = zi.import_archive(c, sp["id"], pdir, Path(zpath), name)
    except zi.ZipImportError as exc:
        return {"ok": False, "error": "ARCHIVE_REFUSEE", "detail": str(exc)}, exc.code
    except (OSError, ValueError, RuntimeError) as exc:     # ex. conflit fichier / dossier dans l'archive
        return {"ok": False, "error": "ARCHIVE_REFUSEE", "detail": f"{type(exc).__name__}: {exc}"[:400]}, 400
    Queue(c.db_path).event("zip_import", f"archive « {row['name']} » importée dans {row['dir']}", sp["id"])
    return {"ok": True, "import": row, "space": sp["id"]}, 200


def zip_analyse(project_id, iid: int, engine: str = "claude", timeout_s: int = 600, run=None) -> dict:
    """Avis de l'IA sans outils (dossier vide du Chat Généraliste) ; repli automatique en cas d'échec."""
    zi = _zip()
    c = cfg()
    sp = space(project_id, c)
    doc = read_doc(Path(sp["path"]) / "PROJECT.md", 6000) if sp and sp["kind"] == "project" else ""
    if run is None:
        if engine not in Registry(c.registry_path).engines():
            run = None
        else:
            def run(prompt):
                return run_space_engine(sp, engine, prompt, timeout_s, c, free=True)
    store = zi.Store(c.db_path)
    store.update(iid, engine=engine)
    return zi.analyse(store, sp["id"], iid, sp, run, doc or "")


def zip_list(project_id) -> tuple[dict, int]:
    c = cfg()
    sp, err = zip_space(project_id, c)
    if err:
        return err
    return {"ok": True, "project": sp["id"], "can_mission": sp["kind"] == "project",
            "imports": _zip().Store(c.db_path).list(sp["id"])}, 200


def zip_mission(body: dict) -> tuple[dict, int]:
    zi = _zip()
    c = cfg()
    sp, err = zip_space(body.get("project"), c)
    if err:
        return err
    if sp["kind"] != "project":
        return {"ok": False, "error": "ESPACE_SANS_ROBOT",
                "detail": "Le Chat Généraliste n'a pas de Robot Ouvrier : créez d'abord un projet depuis l'archive."}, 400
    try:
        r = zi.create_mission(c, sp["id"], int(body.get("id")))
    except zi.ZipImportError as exc:
        return {"ok": False, "error": str(exc)}, exc.code
    except (TypeError, ValueError):
        return {"ok": False, "error": "IMPORT_INVALIDE"}, 400
    return {"ok": True, **r}, 200


def zip_new_project(body: dict) -> tuple[dict, int]:
    zi = _zip()
    c = cfg()
    sp, err = zip_space(body.get("project"), c)
    if err:
        return err
    new_id = str(body.get("project_id") or "").strip()
    if new_id in RESERVED_IDS:
        return {"ok": False, "error": f"identifiant réservé : {new_id}"}, 400
    try:
        r = zi.new_project_from_import(c, sp["id"], int(body.get("id")), new_id, body.get("title") or None)
    except zi.ZipImportError as exc:
        return {"ok": False, "error": str(exc)}, exc.code
    except RegistryError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except (TypeError, ValueError) as exc:
        return {"ok": False, "error": str(exc) or "IMPORT_INVALIDE"}, 400
    return {"ok": True, **r}, 200


# ====================================================================== 🧪 Essai de modèle (brain-model-trial-1.0)
def _trial():
    from . import model_trial  # noqa: PLC0415
    return model_trial


def trial_space(project_id, c: Config | None = None) -> tuple[dict | None, tuple[dict, int] | None]:
    sp = space(project_id, c)
    if not sp:
        return None, ({"ok": False, "error": "ESPACE_INCONNU"}, 404)
    if sp["readonly"]:
        return None, ({"ok": False, "error": "LECTURE_SEULE",
                       "detail": "Fidia Horizon est une vitrine protégée : aucun essai de modèle n'y est possible."}, 403)
    if sp["kind"] != "project":
        return None, ({"ok": False, "error": "ESPACE_SANS_PROJET",
                       "detail": "Choisissez un projet : l'essai travaille sur une copie locale de son dépôt Git."}, 400)
    return sp, None


def trial_engines(c: Config, sp: dict) -> list[dict]:
    specs = Registry(c.registry_path).engines()
    order = list(dict.fromkeys(list(sp.get("engines") or []) + list(specs)))
    return [{"name": n, "model": str(specs[n].get("model") or ""),
             "model_choice": any("{model}" in str(a) for a in specs[n].get("cmd") or []),
             "installed": engines_mod.available(specs[n])} for n in order if n in specs]


def trial_list(project_id) -> tuple[dict, int]:
    c = cfg()
    sp, err = trial_space(project_id, c)
    if err:
        return err
    mt = _trial()
    return {"ok": True, "project": sp["id"], "root": str(c.trials_root), "busy": mt._lock_busy(c),
            "engines": trial_engines(c, sp), "essais": mt.list_trials(c, sp["id"])}, 200


def trial_start(body: dict, background: bool = True, **kw) -> tuple[dict, int]:
    """Contrôles + verrou immédiats ; la copie, le modèle et les tests tournent ensuite (fil d'exécution séparé)."""
    mt = _trial()
    c = cfg()
    sp, err = trial_space(body.get("project"), c)
    if err:
        return err
    try:
        timeout = int(body["timeout_s"]) if body.get("timeout_s") else None
    except (TypeError, ValueError):
        return {"ok": False, "error": "DELAI_INVALIDE"}, 400
    t = mt.Trial(c, sp["id"], str(body.get("engine") or ""), str(body.get("instructions") or ""),
                 subject=str(body.get("subject") or "") or None, model=str(body.get("model") or "") or None,
                 timeout_s=timeout, **kw)
    try:
        rec = t.prepare()
    except mt.TrialError as exc:
        return {"ok": False, "error": "ESSAI_REFUSE", "detail": str(exc)}, exc.code
    Queue(c.db_path).event("model_trial", f"essai « {rec['name']} » ({rec['engine']} · {rec['model']}) lancé "
                           f"sur la branche {rec['branch']}", sp["id"])
    if background:
        threading.Thread(target=t.execute, daemon=True).start()
    else:
        rec = t.execute()
    return {"ok": True, "essai": rec}, 200


def trial_doc(project_id, name, what="patch") -> tuple[dict, int]:
    mt = _trial()
    c = cfg()
    sp, err = trial_space(project_id, c)
    if err:
        return err
    try:
        return {"ok": True, "name": name, "what": what, "text": mt.read_report(c, sp["id"], str(name or ""), what)}, 200
    except mt.TrialError as exc:
        return {"ok": False, "error": str(exc)}, exc.code


def trial_remove_clone(body: dict) -> tuple[dict, int]:
    mt = _trial()
    c = cfg()
    sp, err = trial_space(body.get("project"), c)
    if err:
        return err
    try:
        return {"ok": True, **mt.remove_clone(c, sp["id"], str(body.get("name") or ""))}, 200
    except mt.TrialError as exc:
        return {"ok": False, "error": str(exc)}, exc.code
