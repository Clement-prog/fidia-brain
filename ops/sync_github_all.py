#!/usr/bin/env python3
"""Synchronisation GitHub sécurisée de tous les projets actifs de Fidia Brain.

Pour chaque projet actif du registre (`projects.yaml`) qui possède un dépôt Git ET un remote `origin` :
  1. scanne l'index (fichiers suivis) et les commits non poussés à la recherche de secrets
     (jetons `AIza…`, `sk-…`, `pplx-…`, `ghp_…`, blocs `PRIVATE KEY` suivis d'un vrai corps de clé)
     et de fichiers sensibles
     (`.env`, `*.db`, `*.sqlite*`, `*.pem`, `*.key` + motifs `sensitive_patterns` du registre) ;
  2. en cas de détection : bloque le push de CE projet et écrit une alerte dans le rapport ;
  3. sinon, si `auto_push: true` : `git push origin <branche>` des commits DÉJÀ validés.
     Jamais de `git add`, jamais de commit, jamais de `--force`.

Usage :
  ops/sync_github_all.py --dry-run          # analyse + rapport, aucun push, aucun fetch
  ops/sync_github_all.py                    # analyse + push des projets sains
Options : --registry, --report, --project <id> (répétable).
Code de sortie : 0 = tout sain ; 1 = au moins un projet bloqué ou en erreur ; 2 = erreur d'usage.
Le rapport ne recopie JAMAIS la valeur d'un secret (seulement fichier, ligne et type).
"""
from __future__ import annotations

import argparse
import fnmatch
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from autopilot.registry import Registry, is_within  # noqa: E402

TZ = ZoneInfo("Europe/Paris")
DEFAULT_REGISTRY = ROOT / "projects.yaml"
DEFAULT_REPORT = ROOT / "var" / "sync_github_report.md"

# Motifs de jetons (construits par morceaux pour que ce fichier ne se détecte pas lui-même).
SECRET_PATTERNS = {
    "clé Google (AIza…)": re.compile(r"AIza" + r"[0-9A-Za-z_\-]{30,}"),
    "clé OpenAI/Anthropic (sk-…)": re.compile(r"(?<![A-Za-z0-9_\-])s" + r"k-(?:ant-|proj-)?[A-Za-z0-9_\-]{20,}"),
    "clé Perplexity (pplx-…)": re.compile(r"pp" + r"lx-[A-Za-z0-9]{20,}"),
    "jeton GitHub (ghp_…)": re.compile(r"gh" + r"p_[A-Za-z0-9]{30,}"),
}
# Clé privée : l'en-tête seul (fixture de test, documentation) ne suffit PAS à bloquer. Il faut un vrai corps
# de clé juste après : ≥ 40 caractères base64, en tolérant les sauts de ligne (réels ou échappés « \n ») et
# les en-têtes PEM chiffrés (« Proc-Type: … », « DEK-Info: … »). Analyse multi-lignes (fichier ou ajout entier).
PRIVATE_KEY_NAME = "clé privée (PRIVATE KEY)"
PRIVATE_KEY_HEADER_RX = re.compile(r"-----BEGIN [A-Z ]*PRIV" + r"ATE KEY-----")
_SEP = r"(?:\s|\\[nr])*"
PRIVATE_KEY_RX = re.compile(PRIVATE_KEY_HEADER_RX.pattern + _SEP
                            + r"(?:[A-Za-z][A-Za-z-]*:[^\n]*?(?:\n|\\n)" + _SEP + r")*"
                            + r"[A-Za-z0-9+/=]{40,}")
# Faux jetons manifestes des tests (« sk-test-… », « …-fake-… », « …dummy… ») : ignorés.
# Volontairement étroit : un vrai jeton OpenAI/Anthropic/Google/GitHub ne contient jamais ces mots.
PLACEHOLDER_RX = re.compile(r"(?i)^(?:s" + r"k-(?:ant-|proj-)?)?(?:test|fake|dummy|example|placeholder|xxxx)")


def is_placeholder(token: str) -> bool:
    return bool(PLACEHOLDER_RX.match(token)) or bool(re.search(r"(?i)fake|dummy|placeholder|x{8,}", token))


# Fichiers toujours sensibles, quel que soit le registre.
BASE_SENSITIVE = [".env", ".env.*", "*.db", "*.db-*", "*.sqlite", "*.sqlite*", "*.pem", "*.key"]
ENV_EXAMPLES = (".env.example", ".env.sample", ".env.template", ".env.dist")
SACRED = ((23, 25), (1, 20))   # créneau sacré élargi Brain (23h25–01h20 Paris) : aucun réseau hors --dry-run


@dataclass
class Result:
    id: str
    path: str
    branch: str = ""
    status: str = "?"          # SAIN, BLOQUÉ, IGNORÉ, ERREUR
    action: str = ""
    unpushed: int = 0
    findings: list[str] = field(default_factory=list)


def git(path, *args, timeout=120, check=True) -> str:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0",
               GIT_SSH_COMMAND=os.environ.get("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=20"))
    r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.quotepath=off", "-C", str(path), *args],
                       capture_output=True, text=True, errors="replace", timeout=timeout, env=env)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:2])} : {r.stderr.strip()[:300]}")
    return r.stdout


def in_sacred_slot(now: datetime) -> bool:
    hm = (now.hour, now.minute)
    return hm >= SACRED[0] or hm < SACRED[1]


def path_is_sensitive(rel: str, patterns: list[str]) -> str | None:
    """Renvoie le motif qui rend `rel` sensible, sinon None."""
    base = rel.rsplit("/", 1)[-1]
    if base in ENV_EXAMPLES:
        return None
    for pat in list(BASE_SENSITIVE) + list(patterns or []):
        if pat.endswith("/"):                       # motif de dossier : history/, data/, var/
            d = pat.rstrip("/")
            if rel.startswith(d + "/") or f"/{d}/" in f"/{rel}":
                return pat
        elif fnmatch.fnmatch(base, pat) or fnmatch.fnmatch(rel, pat):
            return pat
    return None


def has_private_key(text: str) -> bool:
    """Vrai seulement si un en-tête `PRIVATE KEY` est suivi d'un vrai contenu de clé encodé."""
    return any(not is_placeholder(m.group(0)) for m in PRIVATE_KEY_RX.finditer(text))


def scan_text(text: str) -> list[str]:
    """Types de secrets présents dans `text` (faux jetons de test manifestes et en-têtes de clé nus exclus)."""
    found = [name for name, rx in SECRET_PATTERNS.items()
             if any(not is_placeholder(m.group(0)) for m in rx.finditer(text))]
    if has_private_key(text):
        found.append(PRIVATE_KEY_NAME)
    return found


def scan_index(path, patterns) -> list[str]:
    """Fichiers suivis (index) : noms sensibles + contenu (git grep --cached, binaires ignorés)."""
    out = []
    for rel in git(path, "ls-files", "-z").split("\0"):
        if rel and (pat := path_is_sensitive(rel, patterns)):
            out.append(f"index : fichier sensible suivi `{rel}` (motif `{pat}`)")
    for name, rx in SECRET_PATTERNS.items():
        r = subprocess.run(["git", "-C", str(path), "grep", "--cached", "-I", "-n", "-P", "-e", rx.pattern],
                           capture_output=True, text=True, errors="replace", timeout=120)
        if r.returncode not in (0, 1):    # -P indisponible : repli sur une lecture Python des fichiers suivis
            hits = _grep_python(path, rx)
        else:
            hits = []
            for ln in r.stdout.splitlines():
                parts = ln.split(":", 2)
                if len(parts) == 3 and any(not is_placeholder(m.group(0)) for m in rx.finditer(parts[2])):
                    hits.append(f"{parts[0]}:{parts[1]}")
        for h in hits[:20]:
            out.append(f"index : {name} dans `{h}`")
    for h in _private_keys_in_index(path)[:20]:
        out.append(f"index : {PRIVATE_KEY_NAME} dans `{h}`")
    return out


def _private_keys_in_index(path) -> list[str]:
    """Fichiers suivis contenant un en-tête de clé privée SUIVI d'un vrai corps de clé (`fichier:ligne`)."""
    r = subprocess.run(["git", "-C", str(path), "grep", "--cached", "-I", "-l", "-E", "-e",
                        PRIVATE_KEY_HEADER_RX.pattern], capture_output=True, text=True, errors="replace", timeout=120)
    candidates = [x for x in r.stdout.splitlines() if x] if r.returncode in (0, 1) else \
        [x for x in git(path, "ls-files", "-z").split("\0") if x]
    hits = []
    for rel in candidates:
        blob = subprocess.run(["git", "-C", str(path), "show", f":{rel}"], capture_output=True, timeout=60).stdout
        if b"\0" in blob[:8000]:
            continue
        text = blob.decode("utf-8", "replace")
        for m in PRIVATE_KEY_RX.finditer(text):
            if not is_placeholder(m.group(0)):
                hits.append(f"{rel}:{text.count(chr(10), 0, m.start()) + 1}")
    return hits


def _grep_python(path, rx) -> list[str]:
    hits = []
    for rel in git(path, "ls-files", "-z").split("\0"):
        if not rel:
            continue
        blob = subprocess.run(["git", "-C", str(path), "show", f":{rel}"], capture_output=True, timeout=60).stdout
        if b"\0" in blob[:8000]:
            continue
        for n, line in enumerate(blob.decode("utf-8", "replace").splitlines(), 1):
            if any(not is_placeholder(m.group(0)) for m in rx.finditer(line)):
                hits.append(f"{rel}:{n}")
    return hits


def unpushed_commits(path, branch) -> list[str]:
    return [c for c in git(path, "rev-list", branch, "--not", "--remotes=origin").split() if c]


def scan_commits(path, commits, patterns) -> list[str]:
    out = []
    for c in commits:
        short = c[:8]
        for rel in git(path, "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "-z",
                       "--diff-filter=d", c).split("\0"):
            if rel and (pat := path_is_sensitive(rel, patterns)):
                out.append(f"commit {short} : ajoute le fichier sensible `{rel}` (motif `{pat}`)")
        diff = git(path, "show", "--format=", "--no-color", "--no-ext-diff", "--unified=0", c)
        current = "?"
        added: dict[str, list[str]] = {}
        for line in diff.splitlines():
            if line.startswith("+++ "):
                current = line[6:] if line.startswith("+++ b/") else line[4:]
            elif line.startswith("+") and not line.startswith("+++"):
                added.setdefault(current, []).append(line[1:])
                for name in scan_text(line):
                    if name != PRIVATE_KEY_NAME:
                        out.append(f"commit {short} : {name} dans `{current}`")
        for rel, lines in added.items():         # clé privée : en-tête + corps sur plusieurs lignes ajoutées
            if has_private_key("\n".join(lines)):
                out.append(f"commit {short} : {PRIVATE_KEY_NAME} dans `{rel}`")
    return out


def sync_project(p: dict, protected: list[str], dry_run: bool) -> Result:
    res = Result(id=p["id"], path=str(p.get("path", "")))
    path = Path(res.path)
    if p.get("status", "active") != "active":
        res.status, res.action = "IGNORÉ", f"statut « {p.get('status')} »"
        return res
    if not p.get("self_project") and any(is_within(path, prot) for prot in protected):
        res.status, res.action = "IGNORÉ", "chemin protégé (lecture seule)"
        return res
    if not (path / ".git").exists():
        res.status, res.action = "IGNORÉ", "pas de dépôt Git"
        return res
    if "origin" not in git(path, "remote").split():
        res.status, res.action = "IGNORÉ", "pas de remote origin (dépôt GitHub à créer)"
        return res
    branch = str(p.get("branch") or "")
    if not branch or git(path, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).strip() == "":
        branch = git(path, "rev-parse", "--abbrev-ref", "HEAD").strip()
    res.branch = branch
    patterns = list((p.get("impact_rules") or {}).get("sensitive_patterns") or p.get("sensitive_patterns") or [])

    try:
        if not dry_run:
            git(path, "fetch", "--quiet", "origin", timeout=180, check=False)
        commits = unpushed_commits(path, branch)
        res.unpushed = len(commits)
        res.findings = scan_index(path, patterns) + scan_commits(path, commits, patterns)
    except (RuntimeError, subprocess.SubprocessError) as exc:
        res.status, res.action = "ERREUR", f"analyse impossible : {exc}"
        return res

    if res.findings:
        res.status, res.action = "BLOQUÉ", "push bloqué : détection suspecte (voir alertes)"
        return res
    res.status = "SAIN"
    if not commits:
        res.action = "à jour (rien à pousser)"
    elif not p.get("auto_push"):
        res.action = f"{len(commits)} commit(s) à pousser — auto_push désactivé, push manuel"
    elif dry_run:
        res.action = f"[dry-run] pousserait {len(commits)} commit(s) : git push origin {branch}"
    else:
        try:
            git(path, "push", "origin", f"refs/heads/{branch}:refs/heads/{branch}", timeout=300)
            res.action = f"{len(commits)} commit(s) poussé(s) vers origin/{branch}"
        except (RuntimeError, subprocess.SubprocessError) as exc:
            res.status, res.action = "ERREUR", f"push refusé : {exc}"
    return res


def render_report(results: list[Result], dry_run: bool, now: datetime, note: str = "") -> str:
    lines = [
        "# Rapport de synchronisation GitHub — Fidia Brain",
        "",
        f"- Exécution : {now.strftime('%d/%m/%Y %H:%M:%S')} (Paris){' — **DRY-RUN** (aucun push, aucun fetch)' if dry_run else ''}",
        "- Règles : aucun `git add` automatique, push des seuls commits déjà validés, blocage au moindre soupçon de secret.",
    ]
    if note:
        lines += ["", f"> {note}"]
    lines += ["", "| Projet | Branche | Statut | Commits non poussés | Action |", "|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| `{r.id}` | `{r.branch or '-'}` | {r.status} | {r.unpushed} | {r.action} |")
    blocked = [r for r in results if r.findings]
    lines += ["", "## Alertes"]
    if not blocked:
        lines.append("Aucune détection suspecte.")
    for r in blocked:
        lines += ["", f"### 🚨 `{r.id}` — push BLOQUÉ", ""]
        lines += [f"- {f}" for f in r.findings[:50]]
        if len(r.findings) > 50:
            lines.append(f"- … et {len(r.findings) - 50} autre(s)")
        lines.append("- Que faire : retirer le fichier de l'index (`git rm --cached <fichier>`), l'ajouter au "
                     "`.gitignore`, réécrire le commit fautif si besoin, et **régénérer la clé** si elle a fuité.")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Synchronisation GitHub sécurisée des projets Fidia Brain")
    ap.add_argument("--dry-run", action="store_true", help="analyse et rapport seulement (ni fetch ni push)")
    ap.add_argument("--registry", default=os.environ.get("BRAIN_REGISTRY", str(DEFAULT_REGISTRY)))
    ap.add_argument("--report", default=str(DEFAULT_REPORT))
    ap.add_argument("--project", action="append", help="limiter à ce projet (répétable)")
    args = ap.parse_args(argv)

    now = datetime.now(TZ)
    report = Path(args.report)
    report.parent.mkdir(parents=True, exist_ok=True)
    if not args.dry_run and in_sacred_slot(now):
        report.write_text(render_report([], False, now, "Créneau sacré 23h25–01h20 : synchronisation reportée."),
                          encoding="utf-8")
        print("créneau sacré 23h25–01h20 : rien n'est fait")
        return 0
    try:
        reg = Registry(args.registry)
        projects = reg.projects()
        protected = reg.protected_paths()
    except Exception as exc:  # registre illisible : on ne pousse rien
        print(f"registre illisible : {exc}", file=sys.stderr)
        return 2
    if args.project:
        unknown = set(args.project) - {p["id"] for p in projects}
        if unknown:
            print(f"projet(s) inconnu(s) : {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2
        projects = [p for p in projects if p["id"] in args.project]

    results = [sync_project(p, protected, args.dry_run) for p in projects]
    report.write_text(render_report(results, args.dry_run, now), encoding="utf-8")
    for r in results:
        print(f"{r.status:7} {r.id:20} {r.action}")
    print(f"rapport : {report}")
    return 1 if any(r.status in ("BLOQUÉ", "ERREUR") for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
