"""🩺 Diagnostic Serveur & Projets (`brain-voice-diag-1.0`, 12/12/2026).

LECTURE SEULE STRICTE : aucune écriture sur le disque. Les commandes Git passent sans verrou optionnel
(GIT_OPTIONAL_LOCKS=0 : pas même l'index n'est rafraîchi) ; les tests unitaires d'un projet tournent dans
l'enveloppe système avec le disque ENTIER en lecture seule (aucun chemin ouvert en écriture, /tmp privé jeté à
la fin, PYTHONDONTWRITEBYTECODE) et un délai court. Les résultats ne sont gardés qu'en mémoire.

Trois volets :
  1. santé du serveur : durée de fonctionnement, charge, mémoire, disque `/`, services, port 8765 ;
  2. projets (projects.yaml + Fidia Horizon en lecture seule) : Git, PROJECT.md / STATE.md, missions, tests ;
  3. moteurs & sécurité : les 3 IA, modèles actifs (var/models_status.json), robot, créneau 23:25–01:20.

Chaque constat est rédigé en langage clair : {niveau, titre, detail, conseil, projet, mission}.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import engines as engines_mod
from . import sandbox
from .config import Config
from .registry import Registry, RegistryError
from .runner import fmt_ts, runner_pid, sacred_window
from .taskqueue import EngineLimit

SERVICES = (("fidia-brain", "Console Fidia Brain (cette page)"), ("caddy", "Relais web sécurisé (Caddy)"),
            ("postgresql", "Base de données PostgreSQL (Fidia Horizon)"))
WATCH_PORT = 8765
TEST_TIMEOUT_S = 45
TEST_CACHE_S = 300
LEVELS = {"ok": 0, "attention": 1, "action": 2}
GLOBAL = {0: ("ok", "🟢 Tout est sain"), 1: ("attention", "🟠 Points d'attention"), 2: ("action", "🔴 Action requise")}
_TEST_CACHE: dict = {}
_TEST_LOCK = threading.Lock()


class ReadOnlyQueue:
    """Lecture de la file des missions en mode SQLite « ro » : aucune création, migration ni écriture."""

    def __init__(self, db_path):
        self.uri = f"file:{Path(db_path)}?mode=ro"

    def _q(self, sql, args=()):
        with sqlite3.connect(self.uri, uri=True, timeout=5) as c:
            c.row_factory = sqlite3.Row
            return [dict(r) for r in c.execute(sql, args).fetchall()]

    def counts(self, project_id) -> dict:
        return {r["status"]: r["n"] for r in
                self._q("SELECT status, COUNT(*) n FROM tasks WHERE project_id=? GROUP BY status", (project_id,))}

    def engine_limit(self, engine):
        rows = self._q("SELECT * FROM engine_limits WHERE engine=?", (engine,))
        if not rows:
            return None
        r = rows[0]
        return EngineLimit(r["engine"], r["resume_at"] or 0, r["reason"] or "", r["strikes"])

    def events(self, limit=20, kind=None) -> list[dict]:
        if kind:
            return self._q("SELECT * FROM events WHERE kind=? ORDER BY id DESC LIMIT ?", (kind, limit))
        return self._q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))


# ---------------------------------------------------------------- petites lectures système
def _run(argv, timeout=10) -> tuple[int, str]:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, f"{type(exc).__name__}: {exc}"


def _git(path, *args) -> str:
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    try:
        r = subprocess.run(["git", "-c", "safe.directory=*", "-c", "core.fsmonitor=false", "-C", str(path), *args],
                           capture_output=True, text=True, timeout=20, env=env, stdin=subprocess.DEVNULL)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def fmt_uptime(seconds: float) -> str:
    d, rem = divmod(int(seconds), 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    return (f"{d} j " if d else "") + f"{h} h {m:02d}"


def meminfo(text: str | None = None) -> dict:
    if text is None:
        try:
            text = Path("/proc/meminfo").read_text()
        except OSError:
            return {}
    vals = {}
    for line in text.splitlines():
        k, _, v = line.partition(":")
        parts = v.split()
        if parts and parts[0].isdigit():
            vals[k.strip()] = int(parts[0]) * 1024
    total, avail = vals.get("MemTotal", 0), vals.get("MemAvailable", 0)
    return {"total": total, "available": avail, "used_pct": round(100 * (total - avail) / total, 1) if total else None}


def listen_addresses(port: int, ss_output: str | None = None) -> list[str]:
    """Adresses locales qui écoutent sur `port` (lecture de `ss -ltnH`)."""
    if ss_output is None:
        _, ss_output = _run(["ss", "-ltnH"])
    out = []
    for line in ss_output.splitlines():
        cols = line.split()
        if len(cols) >= 4:
            local = cols[3]
            host, _, p = local.rpartition(":")
            if p == str(port):
                out.append(host)
    return out


def gib(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} Gio"


def finding(level, title, detail, advice="", project=None, mission=None) -> dict:
    return {"level": level, "title": title, "detail": detail, "advice": advice, "project": project, "mission": mission}


# ---------------------------------------------------------------- 1. serveur
def server_health(service_state=None, ss_output=None) -> dict:
    service_state = service_state or (lambda u: _run(["systemctl", "is-active", u])[1].strip() or "inconnu")
    f = []
    try:
        up = float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        up = 0.0
    load1, load5, load15 = os.getloadavg()
    cpus = os.cpu_count() or 1
    mem = meminfo()
    du = shutil.disk_usage("/")
    disk_pct = round(100 * du.used / du.total, 1)

    load_ratio = load5 / cpus
    if load_ratio > 1.5:
        f.append(finding("action", "Processeur saturé", f"Charge moyenne sur 5 min : {load5:.2f} pour {cpus} cœur(s).",
                         "Vérifier quel programme consomme (commande : top) ; éviter de lancer le robot maintenant."))
    elif load_ratio > 0.9:
        f.append(finding("attention", "Processeur très occupé", f"Charge moyenne sur 5 min : {load5:.2f} pour {cpus} cœur(s).",
                         "Rien d'urgent ; les réponses des IA peuvent être plus lentes."))
    if mem.get("used_pct") is not None:
        if mem["used_pct"] >= 95:
            f.append(finding("action", "Mémoire presque pleine", f"{mem['used_pct']} % de la mémoire est utilisée.",
                             "Arrêter un match entre IA ou le robot en cours, puis relancer le diagnostic."))
        elif mem["used_pct"] >= 85:
            f.append(finding("attention", "Mémoire bien remplie", f"{mem['used_pct']} % de la mémoire est utilisée.",
                             "Éviter de lancer deux chantiers lourds en même temps."))
    if disk_pct >= 90:
        f.append(finding("action", "Disque presque plein", f"Disque principal rempli à {disk_pct} % ({gib(du.free)} libres).",
                         "Faire de la place (anciennes sauvegardes, journaux) avant toute nouvelle installation."))
    elif disk_pct >= 80:
        f.append(finding("attention", "Disque bien rempli", f"Disque principal rempli à {disk_pct} % ({gib(du.free)} libres).",
                         "Prévoir un nettoyage dans les prochaines semaines."))

    services = []
    for unit, label in SERVICES:
        st = service_state(unit)
        services.append({"unit": unit, "label": label, "state": st, "ok": st == "active"})
        if st != "active":
            f.append(finding("action", f"Service arrêté : {label}", f"État de « {unit} » : {st}.",
                             f"Le relancer hors créneau 23:25–01:20 : systemctl restart {unit}"))
    addrs = listen_addresses(WATCH_PORT, ss_output)
    exposed = [a for a in addrs if a in ("0.0.0.0", "*", "[::]", "::")]
    port = {"port": WATCH_PORT, "addresses": addrs, "listening": bool(addrs), "exposed": bool(exposed),
            "label": "Oral Trainer (application derrière /oral/)"}
    if exposed:
        f.append(finding("action", f"Port {WATCH_PORT} ouvert à tout Internet",
                         f"L'application écoute sur {', '.join(exposed)} au lieu de 127.0.0.1 : elle est joignable "
                         "en clair, sans le mot de passe du relais.",
                         "Relancer Oral Trainer avec --host 127.0.0.1 (le relais https://fidia.cloud/oral/ suffit)."))
    elif not addrs:
        f.append(finding("attention", f"Rien n'écoute sur le port {WATCH_PORT}",
                         "Oral Trainer ne semble pas démarré : le lien « Ouvrir l'application » répondra en erreur.",
                         "Le démarrer (sur 127.0.0.1) si vous en avez besoin."))
    return {"uptime_s": up, "uptime_txt": fmt_uptime(up), "load": [round(load1, 2), round(load5, 2), round(load15, 2)],
            "cpus": cpus, "memory": {**mem, "total_txt": gib(mem.get("total", 0)), "available_txt": gib(mem.get("available", 0))},
            "disk": {"path": "/", "used_pct": disk_pct, "free_txt": gib(du.free), "total_txt": gib(du.total)},
            "services": services, "port": port, "findings": f}


# ---------------------------------------------------------------- 2. projets
def run_tests_readonly(path: str, verify_cmd: str, timeout: int = TEST_TIMEOUT_S, run=sandbox.run) -> dict:
    """Tests du projet, disque entier en lecture seule (rien n'est écrit), délai court ; résultat gardé en mémoire."""
    key = (path, verify_cmd)
    with _TEST_LOCK:
        hit = _TEST_CACHE.get(key)
        if hit and time.time() - hit["at"] < TEST_CACHE_S:
            return dict(hit, cached=True)
    if not sandbox.systemd_available():
        return {"status": "non_lance", "label": "non lancés (enveloppe système indisponible)", "at": time.time()}
    r = run(["/bin/bash", "-c", verify_cmd], cwd=path, env={"HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1"},
            timeout=timeout, sandbox=True, writable=[], readonly=[path], memory_max="800M")
    tail = (r.output or "").strip().splitlines()[-3:]
    if r.timed_out:
        res = {"status": "delai", "label": f"trop longs pour le diagnostic (> {timeout} s)", "tail": tail}
    elif r.exit_code == 0:
        res = {"status": "ok", "label": "✅ réussis", "tail": tail}
    else:
        res = {"status": "echec", "label": f"❌ en échec (code {r.exit_code})", "tail": tail}
    res["at"] = time.time()
    res["duration_s"] = round(r.duration, 1)
    with _TEST_LOCK:
        _TEST_CACHE[key] = res
    return dict(res, cached=False)


def project_entries(c: Config) -> list[dict]:
    try:
        projects = Registry(c.registry_path).projects()
    except RegistryError:
        projects = []
    out = [{"id": p["id"], "title": p.get("title") or p["id"], "path": str(p["path"]), "editable": True,
            "self_project": bool(p.get("self_project")), "verify_cmd": p.get("verify_cmd"),
            "branch_expected": p.get("branch")} for p in projects]
    out.append({"id": "fidia-horizon", "title": "🔒 Fidia Horizon (lecture seule)",
                "path": os.environ.get("BRAIN_HORIZON_DIR", "/srv/fidia-horizon"), "editable": False,
                "self_project": False, "verify_cmd": None, "branch_expected": None})
    return out


def project_health(entry: dict, q: ReadOnlyQueue | None, with_tests: bool, run=sandbox.run) -> dict:
    p = Path(entry["path"])
    d = {k: entry[k] for k in ("id", "title", "path", "editable", "self_project")}
    f = []
    if not p.is_dir():
        d.update(exists=False, findings=[finding("action", "Dossier introuvable", f"{p} n'existe pas.",
                                                 "Vérifier le chemin dans projects.yaml.", entry["id"])])
        return d
    d["exists"] = True
    is_git = (p / ".git").exists()
    d["git"] = {"repo": is_git}
    if is_git:
        branch = _git(p, "rev-parse", "--abbrev-ref", "HEAD").strip()
        last = _git(p, "log", "-1", "--date=format:le %d/%m/%Y à %H:%M", "--format=%h|%s|%cd").strip().split("|", 2)
        dirty = [ln[3:] for ln in _git(p, "status", "--porcelain=v1", "--untracked-files=normal").splitlines() if len(ln) > 3]
        d["git"].update(branch=branch, last_commit={"sha": last[0] if last else "", "subject": last[1] if len(last) > 1 else "",
                                                    "when": last[2] if len(last) > 2 else ""},
                        dirty_count=len(dirty), dirty=dirty[:15])
        if entry.get("branch_expected") and branch != entry["branch_expected"]:
            f.append(finding("action", "Mauvaise branche Git",
                             f"Le dossier est sur « {branch} » alors que le robot attend « {entry['branch_expected']} » : "
                             "il refusera d'y travailler.", "Revenir sur la bonne branche (git switch).", entry["id"]))
        if dirty:
            f.append(finding("attention", f"{len(dirty)} fichier(s) modifié(s) non enregistré(s)",
                             "Des changements ne sont pas encore enregistrés dans Git : " + ", ".join(dirty[:5])
                             + (" …" if len(dirty) > 5 else ""),
                             "Les relire puis les enregistrer (commit), ou demander une mission de rangement." if entry["editable"]
                             else "Vitrine protégée : à traiter depuis la session dédiée à Fidia Horizon.", entry["id"],
                             _mission(entry, "Ranger les modifications non enregistrées",
                                      "Des fichiers sont modifiés sans être enregistrés : " + ", ".join(dirty[:10])
                                      + ". Vérifie s'ils sont cohérents et complets, finalise-les, puis mets STATE.md à jour.")))
    else:
        f.append(finding("attention", "Pas de dépôt Git", "Sans Git, aucun retour en arrière n'est possible.",
                         "Initialiser Git (le robot l'exige).", entry["id"]))
    docs = {name: (p / name).is_file() for name in ("PROJECT.md", "STATE.md")}
    d["docs"] = docs
    for name, ok in docs.items():
        if not ok and entry["editable"]:     # Horizon a ses propres repères (AGENTS.md, CLAUDE.md)
            what = "la fiche du projet (objectif, règles)" if name == "PROJECT.md" else "le carnet de bord (mémoire de reprise)"
            f.append(finding("attention", f"{name} absent", f"Il manque {what} : les IA travaillent alors sans repères.",
                             f"Créer {name}.", entry["id"],
                             _mission(entry, f"Créer {name}", f"Crée {name} à la racine du projet : {what}, en français "
                                      "clair, à partir du code existant. Ne modifie rien d'autre.")))
    if q is not None and entry["editable"]:
        counts = q.counts(entry["id"])
        d["missions"] = counts
        if counts.get("blocked"):
            f.append(finding("attention", f"{counts['blocked']} mission(s) bloquée(s)",
                             "Le robot a abandonné après plusieurs essais : il attend votre décision.",
                             "Ouvrir le Robot Ouvrier du projet, lire « pourquoi c'est bloqué », puis Relancer ou Annuler.",
                             entry["id"]))
    tests = {"status": "non_lance", "label": "non lancés"}
    if not entry["editable"]:
        tests["label"] = "non lancés (vitrine protégée : aucune exécution)"
    elif entry["self_project"]:
        tests["label"] = "non relancés ici (Fidia Brain lui-même : ses tests écrivent des fichiers temporaires)"
    elif with_tests and entry.get("verify_cmd") and (p / "tests").is_dir():
        tests = run_tests_readonly(str(p), entry["verify_cmd"], run=run)
        if tests["status"] == "echec":
            f.append(finding("attention", "Tests en échec", "Les tests du projet ne passent plus : "
                             + " / ".join(tests.get("tail") or [])[:300],
                             "Créer une mission de correction pour le robot.", entry["id"],
                             _mission(entry, "Réparer les tests en échec",
                                      f"La commande `{entry['verify_cmd']}` échoue. Dernières lignes : "
                                      + " / ".join(tests.get("tail") or [])[:600]
                                      + "\nCe qu'il faut faire : trouver la cause et corriger le code (pas les tests, "
                                        "sauf s'ils sont faux).\nCe qu'il ne faut pas casser : les fonctions qui marchent.\n"
                                        "Tests : relancer toute la suite.")))
    elif with_tests:
        tests["label"] = "aucun dossier tests/"
    d["tests"] = tests
    d["findings"] = f
    return d


def _mission(entry, title, prompt) -> dict | None:
    if not entry.get("editable"):
        return None
    return {"project_id": entry["id"], "title": title[:200], "description": prompt[:4000]}


# ---------------------------------------------------------------- 3. moteurs & sécurité
def engines_health(c: Config, q: ReadOnlyQueue | None, now: float) -> dict:
    f = []
    try:
        specs = Registry(c.registry_path).engines()
    except RegistryError:
        specs = {}
    try:
        status = json.loads((c.var_dir / "models_status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = {}
    rows = []
    for name in ("claude", "codex", "gemini"):
        spec = specs.get(name)
        installed = bool(spec) and engines_mod.available(spec)
        ms = (status.get("engines") or {}).get(name) or {}
        lim = q.engine_limit(name) if q else None
        limited = bool(lim and lim.resume_at > now)
        rows.append({"name": name, "installed": installed, "active_model": ms.get("active") or (spec or {}).get("model"),
                     "cli_version": ms.get("cli_version"), "limited": limited,
                     "resume_txt": fmt_ts(lim.resume_at) if limited else None})
        if not installed:
            f.append(finding("attention", f"IA indisponible : {name}", f"Le programme de {name} est introuvable sur le serveur.",
                             "Le robot passe aux autres IA ; réinstaller le programme si besoin."))
        elif limited:
            f.append(finding("attention", f"Quota atteint : {name}", f"Reprise prévue le {fmt_ts(lim.resume_at)}.",
                             "Rien à faire : le robot attend ou passe à une autre IA."))
    if rows and not any(r["installed"] for r in rows):
        f.append(finding("action", "Aucune IA disponible", "Ni Claude, ni Codex, ni Gemini ne sont utilisables.",
                         "Vérifier l'installation des programmes."))
    inside, until_end, until_start = sacred_window(now)
    pid = runner_pid(c.lock_path)
    alerts = q.events(5, kind="alert") if q else []
    recent_alerts = [a for a in alerts if now - (a.get("at") or 0) < 86400]
    if recent_alerts:
        f.append(finding("action", "Alerte de sécurité du robot (24 h)", (recent_alerts[0].get("message") or "")[:300],
                         "Lire l'alerte dans le Robot Ouvrier : le robot s'est arrêté par prudence."))
    return {"engines": rows, "models_checked": status.get("checked_txt"),
            "runner": {"active": bool(pid), "pid": pid,
                       "state": "au travail" if pid else "à l'arrêt"},
            "sacred": {"inside": inside, "window": "23:25–01:20 (heure de Paris)",
                       "label": (f"en cours — fin dans {int(until_end // 60)} min" if inside
                                 else f"prochain début dans {int(until_start // 3600)} h {int(until_start % 3600 // 60):02d}")},
            "findings": f}


# ---------------------------------------------------------------- assemblage
def collect(c: Config, with_tests: bool = True, now: float | None = None, service_state=None, ss_output=None,
            run=sandbox.run) -> dict:
    now = time.time() if now is None else now
    t0 = time.time()
    q = ReadOnlyQueue(c.db_path) if c.db_path.exists() else None
    if q is not None:
        try:
            q.counts("_")
        except sqlite3.Error:
            q = None
    server = server_health(service_state, ss_output)
    entries = project_entries(c)
    with ThreadPoolExecutor(max_workers=4) as ex:
        projects = list(ex.map(lambda e: project_health(e, q, with_tests, run), entries))
    eng = engines_health(c, q, now)
    all_f = server["findings"] + [x for p in projects for x in p.get("findings", [])] + eng["findings"]
    worst = max((LEVELS[x["level"]] for x in all_f), default=0)
    level, label = GLOBAL[worst]
    report = {"ok": True, "level": level, "label": label, "generated_at": now, "generated_txt": fmt_ts(now),
              "duration_s": round(time.time() - t0, 1), "with_tests": with_tests,
              "counts": {k: sum(1 for x in all_f if x["level"] == k) for k in ("action", "attention")},
              "server": server, "projects": projects, "engines": eng, "findings": all_f}
    report["report_text"] = report_text(report)
    return report


def report_text(r: dict) -> str:
    s, e = r["server"], r["engines"]
    lines = [f"Diagnostic Fidia Brain — {r['generated_txt']} — {r['label']}", "",
             "SERVEUR",
             f"- En marche depuis {s['uptime_txt']} · charge {s['load'][0]} / {s['load'][1]} / {s['load'][2]} ({s['cpus']} cœurs)",
             f"- Mémoire utilisée : {s['memory'].get('used_pct')} % · disque / : {s['disk']['used_pct']} % ({s['disk']['free_txt']} libres)",
             "- Services : " + ", ".join(f"{x['unit']} {'✅' if x['ok'] else '❌ ' + x['state']}" for x in s["services"]),
             f"- Port {s['port']['port']} : " + (", ".join(s["port"]["addresses"]) or "rien n'écoute")
             + (" ⚠️ ouvert à tout Internet" if s["port"]["exposed"] else ""), "", "PROJETS"]
    for p in r["projects"]:
        g = p.get("git") or {}
        lc = g.get("last_commit") or {}
        lines.append(f"- {p['id']} ({p['path']}) : branche {g.get('branch', '—')}, dernier enregistrement "
                     f"{lc.get('sha', '—')} « {lc.get('subject', '')} » {lc.get('when', '')}, "
                     f"{g.get('dirty_count', 0)} fichier(s) non enregistré(s), tests {((p.get('tests') or {}).get('label') or '—')}")
    lines += ["", "MOTEURS & SÉCURITÉ"]
    for x in e["engines"]:
        lines.append(f"- {x['name']} : {'installé' if x['installed'] else 'absent'}, modèle {x['active_model'] or 'automatique'}"
                     + (f", quota atteint (reprise {x['resume_txt']})" if x["limited"] else ""))
    lines.append(f"- Robot Ouvrier : {e['runner']['state']} · créneau protégé {e['sacred']['window']} : {e['sacred']['label']}")
    if r["findings"]:
        lines += ["", "CONSTATS"]
        for x in r["findings"]:
            icon = "🔴" if x["level"] == "action" else "🟠"
            lines.append(f"{icon} {x['title']}{' [' + x['project'] + ']' if x.get('project') else ''} — {x['detail']}"
                         + (f" → {x['advice']}" if x.get("advice") else ""))
    return "\n".join(lines)
