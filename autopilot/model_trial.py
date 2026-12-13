"""🧪 Essai de modèle : bac à sable isolé sur une copie locale Git (brain-model-trial-1.0).

Principe : on ne touche JAMAIS au dépôt d'origine.
  1. Copie locale `git clone --local --no-hardlinks <projet> <racine>/<projet>-<modele>-<AAAAMMJJ-HHMMSS>`
     (racine : /srv/sandboxes). Pas de `git worktree` : le .git d'origine n'est jamais écrit. `--no-hardlinks` :
     les objets sont copiés, pas partagés, donc une écriture dans la copie ne peut pas atteindre l'original.
     Le lien « origin » est retiré : aucun `git push` possible vers le projet.
  2. Branche dédiée `essai/<modele>/<sujet>` (ex. `essai/gpt-6.3/export-pdf`).
  3. Le moteur choisi travaille dans l'enveloppe habituelle (sandbox.run) : seule la copie est inscriptible ;
     `data/`, le `.git` de la copie et le projet d'origine sont verrouillés ; aucun accès au gestionnaire de
     services (systemctl impossible) ; liaison des ports fixes refusée quand systemd sait l'appliquer
     (SocketBindDeny=any, port éphémère 0 toujours permis) ; tous les processus sont arrêtés à la fin.
     Hors enveloppe (tests), `data/` est mis en lecture seule puis contrôlé par empreintes SHA-256.
  4. Tests avant / après dans la copie, commit sur la branche d'essai, puis restitution dans
     `<racine>/rapports/<nom>/` : RAPPORT.md, essai.patch (git format-patch, à relire puis appliquer à la main),
     essai.json, moteur.log, tests.log. Rien n'est fusionné automatiquement.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import time
import unicodedata
from datetime import datetime
from pathlib import Path

from . import engines as engines_mod
from . import sandbox, scope_guard
from .config import TZ, Config
from .registry import Registry, RegistryError, check_not_protected, is_within

REPORTS_DIR = "rapports"
LOCK_NAME = ".essai.lock"
DATA_DIR = "data"
PATCH_MAX_BYTES = 2 * 1024 * 1024
LOG_TAIL = 4000
MIN_BUDGET_S = 300
NAME_RE = re.compile(r"^[a-z][a-z0-9.-]{1,150}$")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
# Garde-fous ajoutés à l'enveloppe systemd-run pendant l'essai.
TRIAL_PROPERTIES = (
    "SocketBindDeny=any",                                   # aucun port fixe (port 0 éphémère permis)
    "InaccessiblePaths=-/run/systemd/private",             # pas de systemctl : aucun service redémarré
    "InaccessiblePaths=-/run/dbus/system_bus_socket",
)
TRIAL_ENV = {"BRAIN_ESSAI": "1", "HOST": "127.0.0.1", "PORT": "0"}
STATUS_FR = {
    "en_cours": "⏳ en cours", "reussi": "✅ réussi (tests verts, patch prêt)", "tests_ko": "🟠 tests en échec",
    "aucune_modification": "⚪ aucune modification", "refuse": "⛔ refusé par les garde-fous",
    "echec_moteur": "❌ échec du moteur", "delai": "⌛ délai dépassé", "interrompu": "⚠️ interrompu",
    "erreur": "❌ erreur",
}


class TrialError(Exception):
    def __init__(self, msg: str, code: int = 400):
        super().__init__(msg)
        self.code = code


# ---------------------------------------------------------------- noms
def slug(text, maxlen: int = 40, keep_dots: bool = False) -> str:
    t = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"[^a-z0-9.]+" if keep_dots else r"[^a-z0-9]+", "-", t)
    t = re.sub(r"-{2,}", "-", t).strip("-.")
    t = re.sub(r"\.{2,}", ".", t)[:maxlen].strip("-.")
    return t


def model_label(model: str) -> str:
    """« gpt-6.3-astra » → « gpt-6.3-astra » ; « Claude Opus » → « claude-opus » (points gardés : versions)."""
    return slug(model, 40, keep_dots=True) or "modele"


def branch_name(model: str, subject: str) -> str:
    return f"essai/{model_label(model)}/{slug(subject, 40) or 'essai'}"


def valid_branch(branch: str) -> bool:
    r = scope_guard.git(".", "check-ref-format", "--branch", branch, check=False)
    return bool(r.strip()) and ".." not in branch and not branch.endswith(".lock")


def stamp(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%Y%m%d-%H%M%S")


# ---------------------------------------------------------------- data/ en lecture seule
def tree_hashes(root: Path) -> dict:
    """{chemin relatif: sha256 | "<lien>…"} de tout un dossier (fichiers, liens, dossiers vides)."""
    out = {}
    if not root.exists():
        return out
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        d = Path(dirpath)
        if not dirnames and not filenames:
            out[str(d.relative_to(root)) + "/"] = "<dossier>"
        for name in filenames + [n for n in dirnames if (d / n).is_symlink()]:
            f = d / name
            rel = str(f.relative_to(root))
            if f.is_symlink():
                out[rel] = "<lien>" + os.readlink(f)
                continue
            h = hashlib.sha256()
            try:
                with open(f, "rb") as fh:
                    for chunk in iter(lambda: fh.read(1 << 20), b""):
                        h.update(chunk)
                out[rel] = h.hexdigest()
            except OSError as exc:
                out[rel] = f"<illisible {exc.errno}>"
    return out


def set_tree_readonly(root: Path, readonly: bool) -> None:
    """Lecture seule (fichiers 0444, dossiers 0555) ou retour en écriture (0644 / 0755). Liens ignorés."""
    if not root.exists() or root.is_symlink():
        return
    for dirpath, dirnames, filenames in os.walk(root, topdown=not readonly, followlinks=False):
        d = Path(dirpath)
        for name in filenames:
            f = d / name
            if not f.is_symlink():
                with contextlib.suppress(OSError):
                    os.chmod(f, 0o444 if readonly else (stat.S_IMODE(f.stat().st_mode) | 0o200))
        with contextlib.suppress(OSError):
            os.chmod(d, 0o555 if readonly else 0o755)


def data_changes(before: dict, after: dict) -> list[str]:
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


# ---------------------------------------------------------------- état du dépôt d'origine
def source_fingerprint(pdir: Path) -> dict:
    """Empreinte du dépôt d'origine : HEAD, branche, toutes les références, fichiers en cours, config Git."""
    cfg_file = pdir / ".git" / "config"
    return {
        "head": scope_guard.head(pdir),
        "branch": scope_guard.current_branch(pdir),
        "refs": scope_guard.git(pdir, "for-each-ref", "--format=%(refname) %(objectname)", check=False),
        "dirty": sorted(scope_guard.porcelain(pdir, untracked="normal")),
        "config": hashlib.sha256(cfg_file.read_bytes()).hexdigest() if cfg_file.is_file() else None,
    }


def fingerprint_diff(a: dict, b: dict) -> list[str]:
    return [k for k in a if a.get(k) != b.get(k)]


# ---------------------------------------------------------------- stockage des rapports
def reports_root(cfg: Config) -> Path:
    return cfg.trials_root / REPORTS_DIR


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _lock_busy(cfg: Config) -> bool:
    lock = cfg.trials_root / LOCK_NAME
    if not lock.exists():
        return False
    with open(lock, "a+") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fh, fcntl.LOCK_UN)
    return False


def load(cfg: Config, name: str) -> dict | None:
    if not NAME_RE.match(str(name or "")):
        return None
    f = reports_root(cfg) / name / "essai.json"
    if not f.is_file() or f.is_symlink():
        return None
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def list_trials(cfg: Config, project_id: str, limit: int = 20) -> list[dict]:
    root = reports_root(cfg)
    if not root.is_dir():
        return []
    busy = _lock_busy(cfg)
    out = []
    for d in root.iterdir():
        rec = load(cfg, d.name)
        if not rec or rec.get("project") != project_id:
            continue
        if rec.get("status") == "en_cours" and not busy:
            rec["status"] = "interrompu"
        rec["status_txt"] = STATUS_FR.get(rec.get("status"), rec.get("status"))
        rec["clone_present"] = Path(rec.get("clone_dir") or "/nonexistent").is_dir()
        rec.pop("report_md", None)
        out.append(rec)
    out.sort(key=lambda r: r.get("started_at") or 0, reverse=True)
    return out[:limit]


def read_report(cfg: Config, project_id: str, name: str, what: str = "patch") -> str:
    rec = load(cfg, name)
    if not rec or rec.get("project") != project_id:
        raise TrialError("essai introuvable pour ce projet", 404)
    fname = {"patch": "essai.patch", "rapport": "RAPPORT.md", "moteur": "moteur.log", "tests": "tests.log"}.get(what)
    if not fname:
        raise TrialError("document inconnu (patch, rapport, moteur ou tests)", 400)
    f = reports_root(cfg) / name / fname
    if not f.is_file() or f.is_symlink():
        raise TrialError(f"{fname} absent pour cet essai", 404)
    with open(f, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read(PATCH_MAX_BYTES)


def remove_clone(cfg: Config, project_id: str, name: str) -> dict:
    """🧹 Supprime la copie locale d'un essai terminé (le rapport et le .patch sont conservés)."""
    rec = load(cfg, name)
    if not rec or rec.get("project") != project_id:
        raise TrialError("essai introuvable pour ce projet", 404)
    if rec.get("status") == "en_cours" and _lock_busy(cfg):
        raise TrialError("essai en cours : attendez sa fin", 409)
    root = cfg.trials_root
    clone = root / name
    if Path(os.path.realpath(clone)).parent != Path(os.path.realpath(root)) or clone.is_symlink():
        raise TrialError("chemin de copie inattendu : suppression refusée", 400)
    removed = False
    if clone.is_dir():
        set_tree_readonly(clone / DATA_DIR, False)
        shutil.rmtree(clone)
        removed = True
    rec["clone_removed"] = True
    _write_json(reports_root(cfg) / name / "essai.json", rec)
    return {"name": name, "removed": removed}


# ---------------------------------------------------------------- l'essai
class Trial:
    """Usage : t = Trial(cfg, projet, moteur, consigne, …) ; t.prepare() (contrôles + verrou) ; t.execute()."""

    def __init__(self, cfg: Config, project_id: str, engine: str, instructions: str, subject: str | None = None,
                 model: str | None = None, timeout_s: int | None = None, respect_sacred: bool = True,
                 clock=None, run=None, baseline: bool = True, log=None):
        self.cfg = cfg
        self.project_id = str(project_id or "")
        self.engine = str(engine or "")
        self.instructions = str(instructions or "").strip()
        self.subject = (subject or "").strip()
        self.model_override = (model or "").strip() or None
        self.timeout_s = timeout_s
        self.respect_sacred = respect_sacred
        self.clock = clock or time.time
        self.run_fn = run or sandbox.run
        self.baseline = baseline
        self._log = log or (lambda m: None)
        self._lock_fh = None
        self.rec: dict = {}

    # ---------- contrôles (aucune écriture hors de la racine des bacs à sable) ----------
    def prepare(self) -> dict:
        from .runner import effective_protected, sacred_window   # import tardif : runner importe beaucoup
        if len(self.instructions) < 10:
            raise TrialError("consigne trop courte : décrivez ce que le modèle doit essayer (10 caractères au moins)")
        if len(self.instructions) > 20000:
            raise TrialError("consigne trop longue (20 000 caractères au plus)")
        now = self.clock()
        budget_cap = None
        if self.respect_sacred:
            inside, _, until_start = sacred_window(now)
            if inside:
                raise TrialError("créneau protégé 23:25–01:20 (Paris) : essai après 01:20", 409)
            budget_cap = int(until_start - 60)
        reg = Registry(self.cfg.registry_path)
        try:
            project = reg.get(self.project_id)
        except RegistryError as exc:
            raise TrialError(str(exc), 404)
        protected_all = reg.protected_paths()
        pdir = Path(project["path"])
        for prot in effective_protected(project, protected_all):
            if is_within(pdir, prot) or is_within(prot, pdir):
                raise TrialError("projet protégé (ex. Fidia Horizon) : aucun essai possible", 403)
        if not scope_guard.is_git_repo(pdir) or not scope_guard.head(pdir):
            raise TrialError(f"{pdir} n'est pas un dépôt Git avec au moins un commit", 400)
        specs = reg.engines()
        spec = specs.get(self.engine)
        if not spec:
            raise TrialError(f"moteur inconnu : {self.engine} (voir « ./brain check-engines »)", 400)
        spec = dict(spec)
        if self.model_override:
            if not MODEL_RE.match(self.model_override):
                raise TrialError("nom de modèle refusé : lettres, chiffres, « . », « _ », « : » et « - » seulement", 400)
            if self.model_override != str(spec.get("model") or ""):
                if not any("{model}" in str(a) for a in spec.get("cmd") or []):
                    raise TrialError(f"le moteur « {self.engine} » ne permet pas de choisir le modèle "
                                     "(sa commande n'a pas de {model}) : laissez le champ vide", 400)
                spec["model"] = self.model_override
        if not engines_mod.available(spec):
            raise TrialError(f"moteur « {self.engine} » non installé sur ce serveur", 400)
        model = str(spec.get("model") or self.engine)
        root = self.cfg.trials_root
        try:
            check_not_protected(root, protected_all)
        except RegistryError as exc:
            raise TrialError(f"racine des bacs à sable refusée : {exc}", 400)
        if is_within(root, pdir) or is_within(pdir, root):
            raise TrialError("la racine des bacs à sable ne peut pas recouper le projet", 400)
        subject = self.subject or " ".join(self.instructions.split()[:6])
        branch = branch_name(model, subject)
        if not valid_branch(branch):
            raise TrialError(f"nom de branche invalide : {branch}", 400)
        base = str(project.get("branch") or "")
        if not base or not scope_guard.git(pdir, "rev-parse", "--verify", "-q", f"refs/heads/{base}", check=False).strip():
            base = scope_guard.current_branch(pdir)
        task_timeout = int(self.timeout_s or project.get("task_timeout_s", 3600))
        budget = task_timeout if budget_cap is None else min(task_timeout, budget_cap)
        if budget < min(task_timeout, MIN_BUDGET_S):
            raise TrialError("trop proche du créneau protégé de 23:25 (Paris) : essai après 01:20", 409)

        root.mkdir(parents=True, exist_ok=True)
        reports_root(self.cfg).mkdir(parents=True, exist_ok=True)
        fh = open(root / LOCK_NAME, "a+")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fh.close()
            raise TrialError("un essai de modèle est déjà en cours (un seul à la fois)", 409)
        self._lock_fh = fh
        base_name = f"{self.project_id}-{model_label(model)}-{stamp(now)}"
        name, k = base_name, 2
        while (root / name).exists() or (reports_root(self.cfg) / name).exists():
            name, k = f"{base_name}-{k}", k + 1
        self.project, self.pdir, self.spec, self.protected = project, pdir, spec, protected_all
        self.budget = budget
        self.verify_cmd = project.get("verify_cmd")
        self.verify_timeout = int(project.get("verify_timeout_s", 1800))
        self.use_sandbox = bool(project.get("sandbox", True))
        self.memory_max = str(project.get("memory_max", "2500M"))
        self.clone = root / name
        self.report_dir = reports_root(self.cfg) / name
        self.report_dir.mkdir()
        self.rec = {
            "name": name, "project": self.project_id, "project_dir": str(pdir), "engine": self.engine,
            "model": model, "subject": subject, "instructions": self.instructions, "branch": branch,
            "base_branch": base, "base_commit": None, "clone_dir": str(self.clone), "report_dir": str(self.report_dir),
            "status": "en_cours", "step": "préparation", "started_at": now, "started_txt": self._fmt(now),
            "finished_at": None, "budget_s": budget, "sandbox": self.use_sandbox, "verify_cmd": self.verify_cmd,
            "tests_before": None, "tests_after": None, "files": [], "insertions": 0, "deletions": 0,
            "patch": None, "patch_bytes": 0, "commit": None, "data_readonly": None, "notes": [],
        }
        self._save()
        return dict(self.rec)

    # ---------- exécution ----------
    def execute(self) -> dict:
        if not self._lock_fh:
            self.prepare()
        try:
            self._execute()
        except Exception as exc:  # noqa: BLE001 — toujours un rapport, même en cas d'incident
            self.rec["status"] = "erreur"
            self.rec["notes"].append(f"incident : {type(exc).__name__}: {exc}"[:600])
        finally:
            with contextlib.suppress(Exception):
                set_tree_readonly(self.clone / DATA_DIR, False)
            self.rec["finished_at"] = self.clock()
            self.rec["finished_txt"] = self._fmt(self.rec["finished_at"])
            self.rec["step"] = "terminé"
            self.rec["status_txt"] = STATUS_FR.get(self.rec["status"], self.rec["status"])
            with contextlib.suppress(Exception):
                (self.report_dir / "RAPPORT.md").write_text(self.report_markdown(), encoding="utf-8")
            self._save()
            self._release()
        return dict(self.rec)

    def _execute(self) -> None:
        pdir, clone = self.pdir, self.clone
        src_before = source_fingerprint(pdir)
        prot_before = scope_guard.protected_snapshot([p for p in self.protected if not is_within(p, self.cfg.trials_root)])
        if src_before["dirty"]:
            self.rec["notes"].append("le projet d'origine a des fichiers non enregistrés : ils ne sont pas dans la "
                                     "copie (l'essai part du dernier commit)")
        # 1) Copie locale isolée + branche d'essai.
        self._step("copie locale (git clone --local)")
        base = self.rec["base_branch"]
        scope_guard.git(clone.parent, "clone", "--local", "--no-hardlinks", "-q",
                        *(["--branch", base] if base and base != "HEAD" else []), str(pdir), str(clone))
        scope_guard.git(clone, "checkout", "-q", "-b", self.rec["branch"])
        scope_guard.git(clone, "remote", "remove", "origin")
        scope_guard.git(clone, "config", "user.name", "Fidia Brain (essai de modèle)")
        scope_guard.git(clone, "config", "user.email", "brain-essai@localhost")
        self.rec["base_commit"] = scope_guard.head(clone)
        self._save()

        writable, readonly = self._paths()
        tests_log = []
        # 2) Tests de référence (avant le modèle).
        if self.verify_cmd and self.baseline:
            self._step("tests de référence (avant)")
            self.rec["tests_before"] = self._verify(writable, readonly, tests_log, "avant")
            self._reset_clean()

        # 3) data/ en lecture seule, puis le moteur.
        data = clone / DATA_DIR
        data_before = tree_hashes(data)
        self.rec["data_readonly"] = data.exists()
        set_tree_readonly(data, True)
        self._step(f"modèle au travail ({self.engine} · {self.rec['model']})")
        cmd, env, engine_writable = engines_mod.build(self.spec, clone)
        env = {**env, **TRIAL_ENV}
        res = self.run_fn(cmd, cwd=str(clone), env=env, stdin_text=engines_mod.encode_prompt(self.spec, self.prompt()),
                          timeout=self.budget, sandbox=self.use_sandbox, writable=writable + engine_writable,
                          readonly=readonly, memory_max=self.memory_max, unset=engines_mod.unset_env(self.spec),
                          properties=TRIAL_PROPERTIES)
        text, no_answer = engines_mod.decode_output(self.spec, res.output)
        exit_code = 1 if (no_answer and res.exit_code == 0) else res.exit_code
        self.rec.update(engine_exit=exit_code, engine_duration_s=round(res.duration, 1), engine_timed_out=res.timed_out)
        (self.report_dir / "moteur.log").write_text(
            f"$ {self.engine} · modèle {self.rec['model']} (code {exit_code}, {int(res.duration)} s"
            f"{', délai dépassé' if res.timed_out else ''})\n\n{text}", encoding="utf-8")
        self.rec["engine_tail"] = text.strip()[-1500:]
        set_tree_readonly(data, False)

        # 4) Garde-fous : origine intacte, data/ intact, branche et .git de la copie intacts.
        refusals = []
        changed_src = fingerprint_diff(src_before, source_fingerprint(pdir))
        if changed_src:
            refusals.append("le dépôt d'origine a changé pendant l'essai (" + ", ".join(changed_src) + ")")
        dchg = data_changes(data_before, tree_hashes(data))
        if dchg:
            refusals.append("data/ a été modifié (lecture seule exigée) : " + ", ".join(dchg[:10]))
        if scope_guard.current_branch(clone) != self.rec["branch"]:
            refusals.append(f"branche de la copie changée ({scope_guard.current_branch(clone)})")
        elif scope_guard.head(clone) != self.rec["base_commit"]:
            refusals.append("le modèle a fait lui-même un commit dans la copie (interdit : Brain commite)")
        prot = scope_guard.protected_changes(prot_before, scope_guard.protected_snapshot(list(prot_before)))
        if prot and not self.use_sandbox:
            refusals.append("dépôt protégé modifié : " + "; ".join(f"{r} ({' / '.join(v)})" for r, v in prot.items()))
        elif prot:
            self.rec["notes"].append("changement observé dans un dépôt protégé pendant l'essai (hors enveloppe, "
                                     "probablement une autre session) : " + ", ".join(prot))
        if refusals:
            self.rec["status"] = "refuse"
            self.rec["notes"].extend(refusals)
            return
        if res.timed_out:
            self.rec["status"] = "delai"
        elif exit_code != 0:
            self.rec["status"] = "echec_moteur"

        # 5) Tests après, commit sur la branche d'essai, .patch.
        if self.verify_cmd:
            self._step("tests après le modèle")
            self.rec["tests_after"] = self._verify(writable, readonly, tests_log, "après")
            post = data_changes(data_before, tree_hashes(data))
            if post:
                self.rec["status"] = "refuse"
                self.rec["notes"].append("data/ modifié par les tests : " + ", ".join(post[:10]))
                return
        (self.report_dir / "tests.log").write_text("\n\n".join(tests_log) or "(aucune commande de vérification)",
                                                   encoding="utf-8")
        self._step("commit sur la branche d'essai et .patch")
        self._commit_and_patch()
        if self.rec["status"] == "en_cours":
            if not self.rec["files"]:
                self.rec["status"] = "aucune_modification"
            elif self.rec["tests_after"] and not self.rec["tests_after"]["ok"]:
                self.rec["status"] = "tests_ko"
            else:
                self.rec["status"] = "reussi"

    # ---------- briques ----------
    def _paths(self) -> tuple[list[str], list[str]]:
        clone = self.clone
        readonly = [str(clone / ".git"), str(clone / DATA_DIR), str(self.pdir), str(self.pdir / ".git"),
                    str(self.report_dir)]
        return [str(clone)], readonly

    def _verify(self, writable, readonly, tests_log, when: str) -> dict:
        v = self.run_fn(["/bin/bash", "-c", self.verify_cmd], cwd=str(self.clone),
                        env={"HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1", **TRIAL_ENV},
                        timeout=self.verify_timeout, sandbox=self.use_sandbox, writable=writable, readonly=readonly,
                        memory_max=self.memory_max, properties=TRIAL_PROPERTIES)
        ok = v.exit_code == 0 and not v.timed_out
        tests_log.append(f"$ ({when}) {self.verify_cmd} → code {v.exit_code}"
                         f"{' (délai dépassé)' if v.timed_out else ''} en {int(v.duration)} s\n{v.output}")
        return {"ok": ok, "code": v.exit_code, "timed_out": v.timed_out, "duration_s": round(v.duration, 1),
                "summary": summarize_tests(v.output), "tail": v.output.strip()[-LOG_TAIL:]}

    def _reset_clean(self) -> None:
        """Après les tests de référence : la copie revient exactement au commit de départ (caches ignorés gardés)."""
        scope_guard.git(self.clone, "checkout", "-q", "--", ".", check=False)
        scope_guard.git(self.clone, "clean", "-fdq", "-e", DATA_DIR, check=False)

    def _commit_and_patch(self) -> None:
        clone, base = self.clone, self.rec["base_commit"]
        scope_guard.git(clone, "add", "-A")
        if not scope_guard.git(clone, "diff", "--cached", "--name-only").strip():
            self.rec["notes"].append("le modèle n'a modifié aucun fichier suivi")
            return
        msg = (f"essai {self.rec['model']} : {self.rec['subject']}\n\n"
               f"Essai de modèle Fidia Brain ({self.engine}) sur une copie locale — à relire avant application.\n")
        scope_guard.git(clone, "commit", "-q", "--no-verify", "-m", msg)
        self.rec["commit"] = scope_guard.head(clone)
        files, ins, dels = [], 0, 0
        for line in scope_guard.git(clone, "diff", "--numstat", base, "HEAD").splitlines():
            parts = line.split("\t", 2)
            if len(parts) != 3:
                continue
            a, d, path = parts
            binary = a == "-"
            files.append({"path": path, "added": None if binary else int(a), "removed": None if binary else int(d)})
            ins += 0 if binary else int(a)
            dels += 0 if binary else int(d)
        status = {}
        for line in scope_guard.git(clone, "diff", "--name-status", base, "HEAD").splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                status[parts[-1]] = {"A": "nouveau", "M": "modifié", "D": "supprimé"}.get(parts[0][:1], "renommé")
        for f in files:
            f["status"] = status.get(f["path"], "modifié")
        self.rec.update(files=files, insertions=ins, deletions=dels)
        patch = scope_guard.git(clone, "format-patch", "--stdout", "--binary", f"{base}..HEAD")
        pfile = self.report_dir / "essai.patch"
        pfile.write_text(patch, encoding="utf-8")
        self.rec.update(patch=str(pfile), patch_bytes=pfile.stat().st_size)

    def prompt(self) -> str:
        return (
            f"ESSAI DE MODÈLE — Fidia Brain (bac à sable isolé)\n"
            f"Projet : {self.project.get('title') or self.project_id}\n"
            f"Tu travailles dans une COPIE LOCALE du projet : {self.clone}\n"
            f"Branche d'essai : {self.rec['branch']} (déjà créée et active).\n\n"
            f"CONSIGNE :\n{self.instructions}\n\n"
            "RÈGLES ABSOLUES DE L'ESSAI :\n"
            f"- N'écris QUE dans {self.clone} ; le projet d'origine ({self.pdir}) et tout le reste du disque sont "
            "verrouillés.\n"
            f"- Le dossier {DATA_DIR}/ est en LECTURE SEULE : ne le modifie pas (toute modification annule l'essai).\n"
            "- Ne fais aucun commit, ne change pas de branche : Brain commite et produit le .patch après les tests.\n"
            "- N'ouvre aucun port réseau fixe, ne lance aucun serveur durable et ne redémarre aucun service "
            "(systemctl est indisponible ici).\n"
            "- Ajoute ou mets à jour les tests utiles ; la commande de vérification sera lancée après toi"
            + (f" : `{self.verify_cmd}`.\n" if self.verify_cmd else ".\n")
            + "- Termine par un court compte rendu en français : ce qui a été fait, ce qui reste incertain.\n"
        )

    def report_markdown(self) -> str:
        r = self.rec

        def tests(t):
            if not t:
                return "non lancés"
            return ("✅ réussis" if t["ok"] else f"❌ en échec (code {t['code']}{', délai dépassé' if t['timed_out'] else ''})") \
                + (f" — {t['summary']}" if t.get("summary") else "") + f" ({t['duration_s']} s)"
        lines = [
            f"# 🧪 Essai de modèle — {r['project']} · {r['model']}",
            "",
            f"- **Résultat** : {STATUS_FR.get(r['status'], r['status'])}",
            f"- **Moteur / modèle** : {r['engine']} · `{r['model']}`",
            f"- **Sujet** : {r['subject']}",
            f"- **Début / fin** : {r.get('started_txt')} → {r.get('finished_txt') or '—'}",
            f"- **Copie locale** : `{r['clone_dir']}` (branche `{r['branch']}`, partie de `{r['base_branch']}` "
            f"au commit `{(r['base_commit'] or '?')[:12]}`)",
            f"- **Enveloppe système** : {'oui' if r['sandbox'] else 'NON (sandbox: false dans projects.yaml)'}"
            f" · data/ en lecture seule : {'oui' if r['data_readonly'] else 'aucun dossier data/'}",
            "",
            "## Tests",
            f"- Commande : `{r['verify_cmd'] or 'aucune'}`",
            f"- Avant le modèle : {tests(r['tests_before'])}",
            f"- Après le modèle : {tests(r['tests_after'])}",
            "",
            "## Différences clés",
        ]
        if r["files"]:
            lines.append(f"{len(r['files'])} fichier(s), +{r['insertions']} / −{r['deletions']} lignes :")
            lines.append("")
            for f in r["files"][:80]:
                delta = "binaire" if f["added"] is None else f"+{f['added']} / −{f['removed']}"
                lines.append(f"- [{f['status']}] `{f['path']}` ({delta})")
        else:
            lines.append("Aucun fichier modifié.")
        lines += ["", "## Fichier .patch"]
        if r["patch"]:
            lines += [f"`{r['patch']}` ({r['patch_bytes']} octets). **Rien n'a été appliqué au projet.** "
                      "Pour l'appliquer à la main sur la version de référence, après relecture :", "",
                      "```bash", f"cd {r['project_dir']}",
                      f"git apply --check {r['patch']}   # vérifie sans rien modifier",
                      f"git am {r['patch']}              # applique (commit compris) ; sinon : git apply {r['patch']}",
                      "```"]
        else:
            lines.append("Aucun .patch produit.")
        if r["notes"]:
            lines += ["", "## Points d'attention"] + [f"- {n}" for n in r["notes"]]
        if r.get("engine_tail"):
            lines += ["", "## Compte rendu du modèle (fin)", "", "```", r["engine_tail"], "```"]
        lines += ["", "_Garde-fous : copie `git clone --local --no-hardlinks` sans lien « origin », data/ en lecture "
                  "seule, aucun service redémarré, aucun port fixe, rien fusionné automatiquement._", ""]
        return "\n".join(lines)

    def _step(self, step: str) -> None:
        self.rec["step"] = step
        self._log(f"🧪 {step}")
        self._save()

    def _save(self) -> None:
        if self.rec and getattr(self, "report_dir", None):
            _write_json(self.report_dir / "essai.json", self.rec)

    def _release(self) -> None:
        if self._lock_fh:
            with contextlib.suppress(OSError):
                fcntl.flock(self._lock_fh, fcntl.LOCK_UN)
            self._lock_fh.close()
            self._lock_fh = None

    def abort(self) -> None:
        """Libère le verrou si l'exécution ne sera finalement pas lancée."""
        if self.rec:
            self.rec.update(status="erreur", step="terminé", finished_at=self.clock())
            self.rec["notes"].append("essai annulé avant le lancement")
            self._save()
        self._release()

    @staticmethod
    def _fmt(ts: float) -> str:
        return datetime.fromtimestamp(ts, TZ).strftime("%d/%m/%Y %H:%M")


def summarize_tests(output: str) -> str:
    """Résumé d'une sortie de tests (unittest / pytest) : « 200 tests, OK » ; chaîne vide si illisible."""
    out = output or ""
    m = re.search(r"Ran (\d+) tests? in", out)
    if m:
        fail = re.search(r"FAILED \(([^)]*)\)", out)
        return f"{m.group(1)} tests, " + (f"échecs : {fail.group(1)}" if fail else "OK")
    m = re.search(r"=+ (.*(?:passed|failed|error).*?) in [\d.]+s", out)
    return m.group(1).strip() if m else ""
