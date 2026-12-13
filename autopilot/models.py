"""Veille des modèles d'IA des 3 moteurs (`./brain check-models`, brain-clarity-1.0, 12/12/2026).

Pour chaque moteur de projects.yaml :
  - modèle configuré (ou « alias » : le moteur suit lui-même son dernier modèle) ;
  - catalogue disponible, lu à la source :
      Gemini (agy)  : commande `agy models` ;
      Codex         : cache officiel <HOME>/.codex/models_cache.json (classement, retraits, remplacements) ;
      Claude        : pas de catalogue ; le modèle réellement utilisé est lu dans une mini-réponse JSON ;
  - mini-test réel (facultatif) : le moteur répond-il, avec quel modèle ?
  - recommandation : uniquement un modèle de la MÊME famille en version strictement plus récente, ou le
    remplaçant officiel d'un modèle annoncé comme retiré. Jamais de retour en arrière.

Le rapport est écrit dans var/models_status.json. L'application d'un modèle est sécurisée : test réel du
nouveau modèle AVANT d'écrire projects.yaml, copie de sauvegarde, second test après écriture, retour
automatique à l'ancien modèle en cas d'échec.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import engines as engines_mod
from . import quota
from . import sandbox
from .config import TZ, Config
from .registry import Registry

WEEKLY_DAY = 0            # lundi
WEEKLY_HOUR = 10          # 10:00 Paris (hors créneau 23:25–01:20 et hors tâches lourdes de la carte des créneaux)
MIN_INTERVAL_S = 6 * 24 * 3600
PING_TIMEOUT_S = 180


def status_path(cfg: Config) -> Path:
    return cfg.var_dir / "models_status.json"


def load_status(cfg: Config) -> dict:
    try:
        return json.loads(status_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(cfg: Config, data: dict) -> None:
    p = status_path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def kind_of(name: str, spec: dict) -> str:
    """claude / codex / gemini d'après le binaire (les faux moteurs des tests peuvent le préciser : `kind`)."""
    if spec.get("kind"):
        return str(spec["kind"])
    b = os.path.basename(str((spec.get("cmd") or [""])[0]))
    return {"claude": "claude", "codex": "codex", "agy": "gemini", "gemini": "gemini"}.get(b, name)


# ------------------------------------------------------------------ versions et familles de modèles
_VER = re.compile(r"^(?P<pre>[a-z]+)-(?P<ver>\d+(?:\.\d+)*)-(?P<fam>.+)$")


def family_version(slug: str):
    """« gpt-6.3-astra » → (« gpt|astra », (6, 3)) ; « gemini-4-neon-high » → (« gemini|neon-high », (4,)).
    « claude-opus-5-5-high » → (« claude|opus-high », (5, 5)). None si non reconnu."""
    s = str(slug or "").lower()
    m = re.match(r"^claude-([a-z]+)-(\d+)-(\d+)(?:-(.+))?$", s)
    if m:
        return f"claude|{m.group(1)}{('-' + m.group(4)) if m.group(4) else ''}", (int(m.group(2)), int(m.group(3)))
    m = _VER.match(s)
    if not m:
        return None
    return f"{m.group('pre')}|{m.group('fam')}", tuple(int(x) for x in m.group("ver").split("."))


def recommend(configured: str | None, catalogue: list[dict]) -> tuple[str | None, str | None]:
    """(modèle recommandé, raison) ; jamais une version plus ancienne, jamais une autre famille sauf remplaçant officiel."""
    if not configured:
        return None, None
    entry = next((m for m in catalogue if m["slug"] == configured), None)
    if entry and entry.get("upgrade"):
        up = entry["upgrade"]
        when = f" (retrait annoncé le {up['retirement_at'][:10]})" if up.get("retirement_at") else ""
        return up["model"], f"remplaçant officiel de {configured}{when}"
    fv = family_version(configured)
    if not fv:
        return None, None
    best = None
    for m in catalogue:
        if m.get("hidden"):
            continue
        other = family_version(m["slug"])
        if other and other[0] == fv[0] and other[1] > fv[1] and (best is None or other[1] > best[1]):
            best = (m["slug"], other[1])
    if best:
        return best[0], f"version plus récente de la même famille que {configured}"
    return None, None


# ------------------------------------------------------------------ catalogues
def run_list(cmd, env=None, timeout=60) -> str:
    full = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDECODE", "CLAUDE_CODE_"))}
    full.update(env or {})
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=full, stdin=subprocess.DEVNULL,
                       cwd="/tmp")
    return r.stdout + "\n" + r.stderr


def catalogue_gemini(spec: dict, lister=run_list) -> tuple[list[dict], str | None]:
    binary = engines_mod.resolve_binary(str(spec["cmd"][0]))
    if not binary:
        return [], "moteur non installé"
    try:
        out = lister([binary, "models"], {k: str(v) for k, v in (spec.get("env") or {}).items()})
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [], f"liste illisible : {exc.__class__.__name__}"
    cat = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and re.match(r"^[a-z0-9][a-z0-9.\-]+$", parts[0].strip()):
            cat.append({"slug": parts[0].strip(), "name": parts[1].strip()})
    return cat, (None if cat else "liste vide")


def catalogue_codex(spec: dict) -> tuple[list[dict], str | None]:
    home = Path(str((spec.get("env") or {}).get("HOME") or os.path.expanduser("~")))
    path = home / ".codex" / "models_cache.json"
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], f"catalogue {path} illisible ({exc.__class__.__name__})"
    cat = []
    for m in sorted(d.get("models") or [], key=lambda x: x.get("priority") or 999):
        cat.append({"slug": m.get("slug"), "name": m.get("display_name") or m.get("slug"),
                    "hidden": m.get("visibility") == "hide", "upgrade": m.get("upgrade") or None})
    return cat, None


# ------------------------------------------------------------------ mini-test réel
MODEL_RE = re.compile(r"\b((?:claude|gpt|gemini|o\d)[a-z0-9.\-]*\d[a-z0-9.\-]*)\b", re.I)


def observed_model(kind: str, raw: str) -> str | None:
    """Modèle réellement utilisé, lu dans la sortie du moteur (meilleur effort)."""
    if kind == "claude":
        for line in raw.splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and isinstance(d.get("modelUsage"), dict) and d["modelUsage"]:
                return max(d["modelUsage"].items(), key=lambda kv: (kv[1] or {}).get("outputTokens", 0)
                           if isinstance(kv[1], dict) else 0)[0]
    m = re.search(r"(?im)^\s*model\s*[:=]\s*([A-Za-z0-9.\-]+)", raw)
    if m:
        return m.group(1)
    for line in raw.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            for k in ("model", "model_id"):
                if isinstance(d.get(k), str):
                    return d[k]
    return None


def ping_cmd(kind: str, spec: dict, d: Path) -> tuple[list, dict, list]:
    cmd, env, writable = engines_mod.build(spec, d)
    if kind == "claude":            # réponse JSON pour lire le modèle réellement utilisé
        if "--output-format" in cmd:
            i = cmd.index("--output-format")
            cmd = cmd[:i] + ["--output-format", "json"] + cmd[i + 2:]
        else:
            cmd = cmd + ["--output-format", "json"]
    return cmd, env, writable


def ping(cfg: Config, name: str, spec: dict, runner=sandbox.run) -> dict:
    """Mini-appel réel (consomme un tout petit peu de quota)."""
    kind = kind_of(name, spec)
    d = cfg.var_dir / "ping"
    d.mkdir(parents=True, exist_ok=True)
    cmd, env, writable = ping_cmd(kind, spec, d)
    try:
        r = runner(cmd, cwd=str(d), env=env, stdin_text=engines_mod.encode_prompt(spec, engines_mod.PING_PROMPT),
                   timeout=PING_TIMEOUT_S, sandbox=sandbox.systemd_available() and bool(spec.get("sandbox", True)),
                   writable=writable, memory_max="1500M", unset=engines_mod.unset_env(spec))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"lancement impossible : {exc}"}
    text, no_answer = engines_mod.decode_output(spec, r.output)
    rl = quota.detect(text, r.exit_code, r.timed_out)
    if rl:
        return {"ok": False, "quota": True, "detail": f"limite de quota : {rl.reason[:160]}"}
    if r.timed_out or r.exit_code != 0 or no_answer:
        return {"ok": False, "detail": f"pas de réponse correcte (code {r.exit_code}) : {' '.join(text.split())[-200:]}"}
    return {"ok": True, "observed": observed_model(kind, r.output), "seconds": round(r.duration, 1)}


# ------------------------------------------------------------------ vérification complète
def check(cfg: Config, do_ping: bool = True, pinger=None, lister=run_list, clock=time.time) -> dict:
    reg = Registry(cfg.registry_path)
    pinger = pinger or (lambda n, s: ping(cfg, n, s))
    previous = load_status(cfg)
    report = {"checked_at": clock(), "checked_txt": fmt(clock()), "engines": {},
              "next_check_txt": fmt(next_due(clock())), "with_ping": do_ping}
    for name, spec in reg.engines().items():
        kind = kind_of(name, spec)
        info = engines_mod.info(name, spec)
        configured = spec.get("model") or None
        uses_placeholder = any("{model}" in str(a) for a in spec.get("cmd") or [])
        if kind == "gemini":
            cat, err = catalogue_gemini(spec, lister)
        elif kind == "codex":
            cat, err = catalogue_codex(spec)
        else:
            cat, err = [], "pas de catalogue : le moteur suit son alias « dernier modèle »"
        rec, why = recommend(configured, cat) if uses_placeholder else (None, None)
        e = {"kind": kind, "installed": info.installed, "cli_version": info.version,
             "configured": configured or "alias automatique (dernier modèle du fournisseur)",
             "pinned": bool(configured and uses_placeholder),
             "in_catalogue": (configured in {m["slug"] for m in cat}) if (configured and cat) else None,
             "catalogue": [m["slug"] for m in cat if not m.get("hidden")][:25], "catalogue_note": err,
             "recommended": rec, "recommended_why": why}
        if configured and cat and not e["in_catalogue"]:
            e["catalogue_note"] = (f"{configured} n'apparaît pas dans le catalogue local (catalogue plus ancien que "
                                   "le modèle) : il reste valable tant que le test réel réussit")
        if do_ping and info.installed:
            p = pinger(name, spec)
            e["ping"] = p
            e["active"] = p.get("observed") or configured
        else:
            old = (previous.get("engines") or {}).get(name) or {}
            e["active"] = old.get("active") or configured
            e["ping"] = old.get("ping")
        report["engines"][name] = e
    report["recommendations"] = [{"engine": n, "model": e["recommended"], "why": e["recommended_why"]}
                                 for n, e in report["engines"].items() if e["recommended"]]
    report["history"] = (previous.get("history") or [])[-20:]
    _save(cfg, report)
    return report


# ------------------------------------------------------------------ application sécurisée
class ApplyError(Exception):
    pass


def apply(cfg: Config, engine: str, model: str, pinger=None, clock=time.time) -> dict:
    """Bascule `engine` sur `model` sans jamais casser un moteur qui fonctionne."""
    reg = Registry(cfg.registry_path)
    specs = reg.engines()
    spec = specs.get(engine)
    if not spec:
        raise ApplyError(f"moteur inconnu : {engine}")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\-]{1,80}", str(model or "")):
        raise ApplyError("nom de modèle invalide")
    if not any("{model}" in str(a) for a in spec.get("cmd") or []):
        raise ApplyError(f"{engine} suit automatiquement le dernier modèle de son fournisseur : rien à appliquer")
    old = spec.get("model")
    if old == model:
        raise ApplyError(f"{engine} utilise déjà {model}")
    pinger = pinger or (lambda n, s: ping(cfg, n, s))
    trial = dict(spec, model=model)
    t = pinger(engine, trial)
    if not t.get("ok"):
        raise ApplyError(f"{model} ne répond pas correctement : configuration inchangée ({t.get('detail')})")
    backup = cfg.var_dir / f"projects.yaml.avant-{engine}-{datetime.fromtimestamp(clock(), TZ):%Y%m%dT%H%M%S}"
    shutil.copy2(cfg.registry_path, backup)
    with reg.edit() as data:
        data["engines"][engine]["model"] = model
    after = pinger(engine, Registry(cfg.registry_path).engines()[engine])
    if not after.get("ok"):
        with reg.edit() as data:
            data["engines"][engine]["model"] = old
        raise ApplyError(f"échec du test après écriture : retour automatique à {old} ({after.get('detail')})")
    st = load_status(cfg)
    st.setdefault("history", []).append({"at": fmt(clock()), "engine": engine, "from": old, "to": model,
                                         "backup": str(backup)})
    eng = (st.get("engines") or {}).get(engine)
    if eng:
        eng.update(configured=model, active=after.get("observed") or model, recommended=None, recommended_why=None,
                   ping=after)
        st["recommendations"] = [r for r in st.get("recommendations") or [] if r["engine"] != engine]
    _save(cfg, st)
    return {"engine": engine, "from": old, "to": model, "backup": str(backup), "test": after}


# ------------------------------------------------------------------ planification hebdomadaire
def fmt(ts) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%d/%m/%Y %H:%M") if ts else "—"


def next_due(now_ts: float) -> float:
    now = datetime.fromtimestamp(now_ts, TZ)
    days = (WEEKLY_DAY - now.weekday()) % 7
    cand = (now + timedelta(days=days)).replace(hour=WEEKLY_HOUR, minute=0, second=0, microsecond=0)
    if cand <= now:
        cand += timedelta(days=7)
    return cand.timestamp()


def is_due(now_ts: float, last_checked: float | None) -> bool:
    """Vrai le lundi entre 10:00 et 23:00 Paris si la dernière vérification date de plus de 6 jours ; rattrapage
    n'importe quel jour (même plage horaire) si elle date de plus de 8 jours (service arrêté le lundi)."""
    now = datetime.fromtimestamp(now_ts, TZ)
    if not (WEEKLY_HOUR <= now.hour < 23):
        return False
    age = now_ts - float(last_checked) if last_checked else float("inf")
    return (now.weekday() == WEEKLY_DAY and age >= MIN_INTERVAL_S) or age >= 8 * 24 * 3600
