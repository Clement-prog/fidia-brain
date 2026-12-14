"""`create-project` : crée un univers projet isolé en une seule action."""
from __future__ import annotations

import os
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
    "Ne pas écrire de code applicatif à ce stade. Ajouter une ligne datée au journal. "
    "La DERNIÈRE étape du plan doit être le « Contrôle d'impact pré-clôture » décrit dans AGENTS.md "
    "(service systemd, route Caddy, aucun secret dans Git, verify_cmd au vert, commit puis push). "
    "Rappel : toute proposition d'un audit externe (Gemini / ChatGPT) passe par une branche `audit/...` "
    "ou est rejouée et validée localement par la commande de vérification avant fusion."
)

# Bloqué par défaut dans tout nouveau projet : secrets, clés, bases, archives, journaux, sauvegardes, caches.
GITIGNORE_PATTERNS = (
    ".env*", "*.pem", "*.key", "*.sqlite*", "*.db*", "*.zip", "*.log", "*.bak*",
    "__pycache__/", "*.pyc", ".pytest_cache/", ".venv/", "data/*.db", "data/*.sqlite*", "history/",
)
GITIGNORE = "\n".join(GITIGNORE_PATTERNS) + "\n"

GITHUB_OWNER_DEFAULT = "Clement-prog"
SENSITIVE_PATTERNS_DEFAULT = [".env*", "*.pem", "*.key", "*.db*", "*.sqlite*", "*.bak*", "*.zip", "history/"]


def github_repo_url(owner: str, project_id: str) -> str:
    return f"git@github.com:{owner}/{project_id}.git"


def impact_rules_skeleton(app_url: str = "", sensitive=None) -> dict:
    """Squelette déclaratif de la cartographie d'impact (à compléter quand le projet expose un service)."""
    return {
        "systemd_service": None,
        "caddy_route": app_url or None,
        "shared_dependencies": [],
        "sensitive_patterns": list(sensitive or SENSITIVE_PATTERNS_DEFAULT),
    }


def _gh_ready() -> bool:
    """Vrai si la CLI `gh` est installée ET authentifiée. Désactivable (tests) par BRAIN_NO_GITHUB=1."""
    if os.environ.get("BRAIN_NO_GITHUB") == "1":
        return False
    gh = shutil.which("gh")
    if not gh:
        return False
    try:
        return subprocess.run([gh, "auth", "status"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _gh_create_repo(owner: str, project_id: str, target: Path) -> tuple[bool, str]:
    """Crée le dépôt PRIVÉ owner/project_id et branche `origin` (sans push). (ok, message)."""
    try:
        r = subprocess.run(["gh", "repo", "create", f"{owner}/{project_id}", "--private",
                            "--source", str(target), "--remote", "origin"],
                           capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    return r.returncode == 0, (r.stderr or r.stdout).strip()


def _github_manual_note(owner: str, project_id: str, target: Path, branch: str) -> str:
    return (
        "\n## GitHub — création du dépôt privé (action manuelle)\n"
        f"La CLI `gh` n'était pas disponible/authentifiée à la création : `origin` pointe déjà vers "
        f"`{github_repo_url(owner, project_id)}`, mais le dépôt doit être créé une fois :\n\n"
        "```\n"
        f"gh repo create {owner}/{project_id} --private\n"
        f"git -C {target} push -u origin {branch}\n"
        "```\n"
        "(ou créer le dépôt privé depuis github.com, puis lancer la seconde commande.)\n"
    )


def _git(path, *args):
    r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", str(path), *args],
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RegistryError(f"git {' '.join(args)} : {r.stderr.strip()}")
    return r.stdout


def _remote_exists(path, name) -> bool:
    r = subprocess.run(["git", "-C", str(path), "remote"], capture_output=True, text=True, timeout=30)
    return name in r.stdout.split()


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
    owner = str(defaults.get("github_owner") or GITHUB_OWNER_DEFAULT)
    github_repo = github_repo_url(owner, project_id)
    use_gh = _gh_ready()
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
        state = _render("STATE.md.tpl", values)
        if not use_gh:
            state += _github_manual_note(owner, project_id, target, branch)
        (target / "STATE.md").write_text(state, encoding="utf-8")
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

        github_note = ""
        if use_gh:
            ok, msg = _gh_create_repo(owner, project_id, target)
            if not ok:
                github_note = f"création GitHub échouée ({msg[:200]}) : à faire à la main"
        if not _remote_exists(target, "origin"):
            _git(target, "remote", "add", "origin", github_repo)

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
            "github_repo": github_repo,
            "impact_rules": impact_rules_skeleton(app_url, defaults.get("sensitive_patterns")),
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
    if github_note:
        q.event("github_manual", github_note, project_id)
    return {**entry, "task_ids": task_ids}
