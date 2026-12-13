"""`create-project` : crée un univers projet isolé en une seule action."""
from __future__ import annotations

import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from string import Template

from .config import TZ, Config
from .registry import ID_RE, Registry, RegistryError, check_not_protected, clean_app_label, clean_app_url, is_within
from .taskqueue import Queue

TEMPLATES = Path(__file__).resolve().parent / "templates"

FIRST_TASK_TITLE = "Initialisation : plan de travail dans STATE.md"
FIRST_TASK_PROMPT = (
    "Lire PROJECT.md. Rédiger dans STATE.md (section « Plan de travail ») un plan de 3 à 7 étapes concrètes "
    "et vérifiables, puis réécrire la « Prochaine étape exacte » (la première étape du plan). "
    "Ne pas écrire de code applicatif à ce stade. Ajouter une ligne datée au journal."
)

GITIGNORE = "__pycache__/\n*.pyc\n.venv/\n.env\n*.log\n"


def _git(path, *args):
    r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", str(path), *args],
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RegistryError(f"git {' '.join(args)} : {r.stderr.strip()}")
    return r.stdout


def _render(name, values) -> str:
    return Template((TEMPLATES / name).read_text(encoding="utf-8")).safe_substitute(values)


def create_project(cfg: Config, project_id: str, title: str | None = None, goal: str | None = None,
                   verify_cmd: str | None = None, engines: list[str] | None = None,
                   tasks: list[str] | None = None, allowed_paths: list[str] | None = None,
                   app_url: str | None = None, app_label: str | None = None) -> dict:
    registry = Registry(cfg.registry_path)
    app_url, app_label = clean_app_url(app_url), clean_app_label(app_label)   # avant toute création
    if not ID_RE.match(project_id or ""):
        raise RegistryError("identifiant invalide : 2 à 40 caractères, minuscules, chiffres et tirets, "
                            "commençant par une lettre (ex. « veille-immo »)")
    data = registry.load()
    defaults = data.get("defaults", {})
    if any(p.get("id") == project_id for p in data["projects"]):
        raise RegistryError(f"le projet « {project_id} » existe déjà au registre")

    protected = registry.protected_paths()
    root = cfg.projects_root
    target = root / project_id
    check_not_protected(root, protected)
    check_not_protected(target, protected)
    if target.exists() or target.is_symlink():
        raise RegistryError(f"{target} existe déjà : aucun écrasement")

    # Par défaut : tout l'univers du projet. Si l'on restreint, STATE.md reste toujours autorisé
    # (l'agent doit pouvoir y consigner l'avancement).
    allowed = [str(target)]
    if allowed_paths:
        allowed = [str(target / "STATE.md")]
        for extra in allowed_paths:
            p = Path(extra) if Path(extra).is_absolute() else target / extra
            if not is_within(p, target):
                raise RegistryError(f"allowed_path hors de l'univers du projet refusé : {extra}")
            if str(p) not in allowed:
                allowed.append(str(p))

    verify = verify_cmd or defaults.get("verify_cmd", "python3 -m unittest discover -s tests")
    engines = engines or defaults.get("engines", ["claude", "codex"])
    unknown = [e for e in engines if e not in data.get("engines", {})]
    if unknown:
        raise RegistryError(f"moteur(s) inconnu(s) : {', '.join(unknown)}")
    branch = f"brain/{project_id}"
    now = datetime.now(TZ)
    values = {
        "project_id": project_id,
        "title": title or project_id,
        "goal": goal or "(à préciser — décrire ici le résultat attendu, en français courant)",
        "path": str(target),
        "branch": branch,
        "verify_cmd": verify,
        "engines": " → ".join(engines),
        "allowed_list": "\n".join(f"  - `{a}`" for a in allowed),
        "created_fr": now.strftime("%d/%m/%Y %H:%M"),
    }

    root.mkdir(parents=True, exist_ok=True)
    target.mkdir()
    try:
        (target / "PROJECT.md").write_text(_render("PROJECT.md.tpl", values), encoding="utf-8")
        (target / "STATE.md").write_text(_render("STATE.md.tpl", values), encoding="utf-8")
        (target / "AGENTS.md").write_text(_render("AGENTS.md.tpl", values), encoding="utf-8")
        (target / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
        (target / ".gitignore").write_text(GITIGNORE, encoding="utf-8")
        (target / "tests").mkdir()
        (target / "tests" / "test_smoke.py").write_text(_render("test_smoke.py.tpl", values), encoding="utf-8")

        _git(target, "init", "-q", "-b", "main")
        _git(target, "config", "user.name", "Fidia Brain")
        _git(target, "config", "user.email", "brain@srv2021161.local")
        _git(target, "add", "-A")
        _git(target, "commit", "-q", "-m", f"init: univers projet {project_id} (Fidia Brain)")
        _git(target, "checkout", "-q", "-b", branch)

        entry = {
            "id": project_id,
            "title": values["title"],
            "path": str(target),
            "branch": branch,
            "allowed_paths": allowed,
            "verify_cmd": verify,
            "engines": engines,
            "status": "active",
            "created_at": now.isoformat(timespec="seconds"),
        }
        if app_url:
            entry["app_url"] = app_url
        if app_label:
            entry["app_label"] = app_label
        with registry.edit() as d:
            if any(p.get("id") == project_id for p in d["projects"]):
                raise RegistryError(f"le projet « {project_id} » existe déjà au registre")
            d["projects"].append(entry)
    except Exception:
        shutil.rmtree(target, ignore_errors=True)  # uniquement le dossier créé à l'instant
        raise

    q = Queue(cfg.db_path)
    first = tasks or [None]
    task_ids = []
    for t in first:
        if t is None:
            task_ids.append(q.add(project_id, FIRST_TASK_TITLE, FIRST_TASK_PROMPT, priority=10))
        else:
            task_ids.append(q.add(project_id, t[:120], t))
    q.event("project_created", f"univers créé : {target}", project_id)
    return {**entry, "task_ids": task_ids}
