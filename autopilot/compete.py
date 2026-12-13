"""Mode compétition : une même tâche confiée en parallèle à 2 (ou 3) moteurs, chacun dans sa copie Git isolée.

Déroulé : copies isolées (git worktree, hors du dossier du projet) → moteurs en parallèle dans
l'enveloppe système → garde-fou de périmètre + verify_cmd pour chaque candidat → commit du candidat
sur sa propre branche → arbitrage (3e moteur en lecture seule, ou grille objective) → comparatif.
Rien n'est fusionné automatiquement : `./brain compete-accept` fusionne le gagnant choisi.
"""
from __future__ import annotations

import json
import re
import shutil
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import engines as engines_mod
from . import handoff, metrics, quota, sandbox, scope_guard
from .config import Config
from .registry import Registry, RegistryError, check_not_protected, is_within
from .runner import build_prompt, check_isolation, fmt_ts, sacred_window, single_worker_lock, task_category
from .taskqueue import Queue

DEFAULT_TOTAL_MEMORY = "4000M"
MIN_BUDGET_S = 300
JUDGE_TIMEOUT_S = 900
DIFF_CHARS = 14000
LABELS = "ABC"


class CompeteError(Exception):
    pass


@dataclass
class Candidate:
    engine: str
    worktree: str
    branch: str
    status: str = "en attente"        # valide / tests KO / hors périmètre / quota / échec moteur / délai
    valid: bool = False
    duration_s: float = 0.0
    exit_code: int | None = None
    verify_ok: bool = False
    verify_tail: str = ""
    files: list = field(default_factory=list)
    insertions: int = 0
    deletions: int = 0
    commit: str | None = None
    note: str = ""

    @property
    def diff_lines(self) -> int:
        return self.insertions + self.deletions


@dataclass
class Result:
    project_id: str
    task_id: int
    base_commit: str
    candidates: list
    winner: str | None
    method: str            # « arbitre <moteur> » / « grille objective » / « seul candidat valide » / « aucun »
    reasons: str
    at: float

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=1)

    @classmethod
    def load(cls, path: Path) -> "Result":
        d = json.loads(path.read_text(encoding="utf-8"))
        d["candidates"] = [Candidate(**c) for c in d["candidates"]]
        return cls(**d)


def result_path(cfg: Config, project_id: str, task_id: int) -> Path:
    return cfg.compete_dir / f"{project_id}-t{task_id}.json"


def grid_rank(cands: list[Candidate]) -> list[Candidate]:
    """Grille objective : valides d'abord, puis diff non vide, puis diff le plus court, puis le plus rapide."""
    return sorted(cands, key=lambda c: (not c.valid, c.diff_lines == 0, c.diff_lines, c.duration_s))


def parse_verdict(text: str, labels: dict[str, str]) -> tuple[str | None, str]:
    """Lit {"gagnant": "A", "raisons": "..."} dans la réponse de l'arbitre ; retourne (moteur, raisons)."""
    for m in reversed(list(re.finditer(r"\{[^{}]*\"gagnant\"[^{}]*\}", text or "", re.S))):
        try:
            d = json.loads(m.group(0))
        except ValueError:
            continue
        lab = str(d.get("gagnant", "")).strip().upper().replace("CANDIDAT", "").strip()
        if lab in labels:
            return labels[lab], str(d.get("raisons", "")).strip()[:1200]
    return None, ""


class Competition:
    def __init__(self, cfg: Config, project_id: str, task_id: int, engines: list[str] | None = None,
                 judge: str | None = "auto", allow_three: bool = False, log=print, clock=time.time,
                 respect_sacred: bool = True):
        self.cfg = cfg
        cfg.ensure()
        self.registry = Registry(cfg.registry_path)
        self.queue = Queue(cfg.db_path, clock=clock)
        self.metrics = metrics.Metrics(cfg.metrics_path, clock=clock)
        self.project_id = project_id
        self.task_id = int(task_id)
        self.wanted = engines
        self.judge = judge
        self.allow_three = allow_three
        self._log = log or (lambda m: None)
        self.clock = clock
        self.respect_sacred = respect_sacred

    def log(self, msg: str) -> None:
        self._log(msg)
        with open(self.cfg.logs_dir / "runner.log", "a", encoding="utf-8") as fh:
            fh.write(f"[{fmt_ts(self.clock())}] [compétition {self.project_id} #{self.task_id}] {msg}\n")

    # ---------- choix des moteurs ----------
    def _usable(self, name: str, specs: dict) -> str | None:
        """None si utilisable, sinon la raison."""
        spec = specs.get(name)
        if not spec:
            return "inconnu au registre"
        if not engines_mod.available(spec):
            return "non installé"
        lim = self.queue.engine_limit(name)
        if lim and lim.resume_at > self.clock():
            return f"quota atteint, reprise le {fmt_ts(lim.resume_at)}"
        return None

    def choose(self, project: dict) -> tuple[list[str], str | None]:
        specs = self.registry.engines()
        if self.wanted:
            names = list(dict.fromkeys(self.wanted))
            for n in names:
                why = self._usable(n, specs)
                if why:
                    raise CompeteError(f"moteur « {n} » indisponible : {why}")
        else:
            order = list(dict.fromkeys(list(project.get("engines", [])) + list(specs)))
            names = [n for n in order if self._usable(n, specs) is None][: 3 if self.allow_three else 2]
        if len(names) < 2:
            raise CompeteError("il faut au moins 2 moteurs disponibles pour une compétition "
                               "(voir « ./brain check-engines »)")
        if len(names) > 2 and not self.allow_three:
            raise CompeteError("3 moteurs en parallèle : ajoutez --trois (mémoire partagée entre les candidats)")
        if len(names) > 3:
            raise CompeteError("au plus 3 moteurs en compétition")
        judge = None
        if self.judge == "auto":
            judge = next((n for n in specs if n not in names and self._usable(n, specs) is None), None)
        elif self.judge and self.judge != "grille":
            if self.judge in names:
                raise CompeteError("l'arbitre ne peut pas être l'un des candidats")
            why = self._usable(self.judge, specs)
            if why:
                raise CompeteError(f"arbitre « {self.judge} » indisponible : {why}")
            judge = self.judge
        return names, judge

    # ---------- copies isolées ----------
    def _worktree_root(self, protected) -> Path:
        root = self.cfg.worktrees_root / self.project_id
        check_not_protected(root, protected)
        return root

    def _prepare(self, pdir: Path, project: dict, names: list[str], protected) -> list[Candidate]:
        root = self._worktree_root(protected)
        root.mkdir(parents=True, exist_ok=True)
        cands = []
        for n in names:
            wt = root / f"t{self.task_id}-{n}"
            br = f"brain-compete/{self.project_id}/t{self.task_id}-{n}"
            remove_worktree(pdir, wt, br)
            scope_guard.git(pdir, "worktree", "add", "-q", "-b", br, str(wt), project["branch"])
            cands.append(Candidate(engine=n, worktree=str(wt), branch=br))
        return cands

    # ---------- exécution ----------
    def run(self) -> Result:
        try:
            project = self.registry.get(self.project_id)
        except RegistryError as exc:
            raise CompeteError(str(exc))
        task = self.queue.get(self.task_id)
        if not task or task.project_id != self.project_id:
            raise CompeteError(f"tâche #{self.task_id} introuvable dans le projet « {self.project_id} »")
        if task.status not in ("pending", "blocked", "review"):
            raise CompeteError(f"tâche #{task.id} au statut « {task.status} » : seules les tâches en attente, "
                               "bloquées ou déjà en compétition peuvent être mises en compétition")
        if project.get("self_project"):
            raise CompeteError("pas de match entre IA sur Fidia Brain lui-même : utilisez une mission simple "
                               "(le robot la valide par les tests puis redémarre la console)")
        protected = self.registry.protected_paths()
        try:
            pdir, allowed = check_isolation(project, protected)
        except Exception as exc:
            raise CompeteError(f"isolement du projet non garanti : {exc}")
        names, judge = self.choose(project)

        task_timeout = int(project.get("task_timeout_s", 3600))
        budget = task_timeout
        if self.respect_sacred:
            inside, _, until_start = sacred_window(self.clock())
            if inside:
                raise CompeteError("créneau sacré 23:25–01:20 Paris en cours : relancez après 01:20")
            budget = int(min(task_timeout, until_start - 60 - (JUDGE_TIMEOUT_S if judge else 0)))
            if budget < min(task_timeout, MIN_BUDGET_S):
                raise CompeteError("trop proche du créneau sacré 23:25 Paris : relancez après 01:20")
        use_sandbox = bool(project.get("sandbox", True))
        total_mb = sandbox.parse_mb(project.get("compete_memory_total", DEFAULT_TOTAL_MEMORY))
        per_mb = min(total_mb // len(names), sandbox.parse_mb(project.get("memory_max", "2500M")))
        verify_cmd = task.verify_cmd or project.get("verify_cmd")
        if not verify_cmd:
            raise CompeteError("aucune verify_cmd définie : impossible de départager les candidats")

        with single_worker_lock(self.cfg.lock_path):
            dirty = scope_guard.porcelain(pdir)
            if dirty:
                self.log("ℹ️  travail non validé dans le projet (ignoré : la compétition part du dernier commit) : "
                         + ", ".join(sorted(dirty)[:8]))
            base = scope_guard.head(pdir)
            main_snap = scope_guard.project_snapshot(pdir)
            prot_before = scope_guard.protected_snapshot(protected)
            cands = self._prepare(pdir, project, names, protected)
            prev_status = task.status
            self.queue.set_status(task.id, "running")
            self.queue.event("compete_start", f"#{task.id} : {' vs '.join(names)}"
                             + (f", arbitre {judge}" if judge else ", grille objective"), self.project_id, task.id)
            self.log(f"⚔️  {' vs '.join(names)} — mémoire {per_mb} Mo par candidat — budget {budget // 60} min")
            try:
                prompt_base = self._prompt(project, task, pdir)
                threads = [threading.Thread(target=self._run_candidate,
                                            args=(c, project, task, pdir, allowed, prompt_base, budget, use_sandbox,
                                                  f"{per_mb}M", verify_cmd, prot_before, protected), daemon=True)
                           for c in cands]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()

                # Le projet principal ne doit pas avoir bougé.
                main_changes = main_project_changes(main_snap)
                if main_changes:
                    for c in cands:
                        c.valid, c.status = False, "hors périmètre"
                    self._alert("Le dossier principal du projet a changé pendant la compétition : aucun gagnant.\n"
                                + main_changes)
                prot_changes = scope_guard.protected_changes(prot_before, scope_guard.protected_snapshot(protected))
                if prot_changes:
                    msg = "; ".join(f"{r} : {' / '.join(v)}" for r, v in prot_changes.items())
                    if use_sandbox:
                        self.queue.event("protected_external_change", msg, self.project_id, task.id)
                    else:
                        for c in cands:
                            c.valid, c.status = False, "hors périmètre"
                        self._alert(f"Dépôt protégé modifié pendant la compétition (sans enveloppe) : {msg}")

                winner, method, reasons = self._decide(cands, judge, task, pdir, use_sandbox, verify_cmd)
            except Exception:
                self.queue.set_status(task.id, prev_status)
                raise
            res = Result(self.project_id, task.id, base or "", cands, winner, method, reasons, self.clock())
            self.cfg.compete_dir.mkdir(parents=True, exist_ok=True)
            result_path(self.cfg, self.project_id, task.id).write_text(res.to_json(), encoding="utf-8")
            cat = task_category(task)
            for c in cands:
                outcome = "rate_limited" if c.status == "quota" else ("done" if c.valid else "fail")
                won = (c.engine == winner) if c.valid else None
                try:
                    self.metrics.record(c.engine, cat, outcome, attempt=1, duration_s=c.duration_s,
                                        project=self.project_id, task_id=task.id, mode="compete", won=won)
                except Exception:
                    pass
            if winner:
                self.queue.set_status(task.id, "review")
                self.queue.event("compete_done", f"#{task.id} gagnant proposé : {winner} ({method})",
                                 self.project_id, task.id)
            else:
                self.queue.set_status(task.id, prev_status if prev_status != "review" else "pending")
                self.queue.event("compete_done", f"#{task.id} aucun candidat valide", self.project_id, task.id)
            return res

    def _alert(self, msg: str) -> None:
        with open(self.cfg.alerts_path, "a", encoding="utf-8") as fh:
            fh.write(f"\n## {fmt_ts(self.clock())} — compétition {self.project_id} · tâche #{self.task_id}\n{msg}\n")
        self.queue.event("alert", msg, self.project_id, self.task_id)
        self.log("🚨 ALERTE : " + msg.replace("\n", " | "))

    def _prompt(self, project, task, pdir) -> str:
        # Même prompt que le runner, sans le travail non validé du dossier principal (absent des copies isolées).
        return build_prompt(project, task, int(project.get("max_attempts", 3)), include_partial=False)

    def _run_candidate(self, c: Candidate, project, task, pdir: Path, allowed, prompt_base, budget, use_sandbox,
                       memory_max, verify_cmd, prot_before, protected) -> None:
        wt = Path(c.worktree)
        try:
            allowed_wt = [str(wt / Path(a).relative_to(pdir)) if Path(a) != pdir else str(wt) for a in allowed]
            spec = self.registry.engines()[c.engine]
            prompt = (prompt_base.replace(str(pdir), str(wt))
                      + f"\n\nMODE COMPÉTITION : tu travailles dans une copie isolée ({wt}) ; un autre moteur traite "
                        "la même tâche en parallèle. Le plus juste et le plus simple gagne : diff minimal, tests verts.")
            cmd, env, engine_writable = engines_mod.build(spec, wt)
            snap = scope_guard.project_snapshot(wt)
            logfile = self.cfg.logs_dir / self.project_id / f"tache-{task.id}-competition-{c.engine}.log"
            logfile.parent.mkdir(parents=True, exist_ok=True)
            res = sandbox.run(cmd, cwd=str(wt), env=env, stdin_text=engines_mod.encode_prompt(spec, prompt),
                              timeout=budget, sandbox=use_sandbox, writable=allowed_wt + engine_writable,
                              readonly=[str(pdir / ".git"), str(pdir)], memory_max=memory_max,
                              unset=engines_mod.unset_env(spec))
            text, no_answer = engines_mod.decode_output(spec, res.output)
            exit_code = 1 if (no_answer and res.exit_code == 0) else res.exit_code
            c.duration_s, c.exit_code = round(res.duration, 1), exit_code
            logfile.write_text(f"$ moteur {c.engine} (code {exit_code}, {int(res.duration)} s)\n\n{text}", encoding="utf-8")

            rep = scope_guard.check(snap, allowed_wt, {}, [])
            if rep.out_of_scope or rep.branch_changed:
                c.status, c.note = "hors périmètre", rep.describe()[:500]
                self._alert(f"Candidat {c.engine} disqualifié par le garde-fou (fichiers laissés pour inspection "
                            f"dans {wt}).\n{rep.describe()}")
                return
            rl = quota.detect(text, exit_code, res.timed_out, now=self.clock())
            if rl:
                prev = self.queue.engine_limit(c.engine)
                strikes = (prev.strikes if prev else 0) + 1
                resume = rl.resume_at or (self.clock() + quota.backoff_seconds(strikes))
                self.queue.set_engine_limit(c.engine, resume, rl.reason, strikes)
                c.status, c.note = "quota", f"{rl.reason[:200]} — reprise {fmt_ts(resume)}"
                return
            if res.timed_out or exit_code != 0:
                c.status = "délai dépassé" if res.timed_out else "échec moteur"
                c.note = " ".join(text.strip().split())[-300:]
                return
            v = sandbox.run(["/bin/bash", "-c", verify_cmd], cwd=str(wt),
                            env={"HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1"},
                            timeout=int(project.get("verify_timeout_s", 1800)), sandbox=use_sandbox,
                            writable=allowed_wt, readonly=[str(pdir / ".git"), str(pdir)], memory_max=memory_max)
            with open(logfile, "a", encoding="utf-8") as fh:
                fh.write(f"\n\n$ verify_cmd : {verify_cmd} (code {v.exit_code})\n{v.output}")
            c.verify_tail = v.output[-1500:]
            rep = scope_guard.check(snap, allowed_wt, {}, [])
            if rep.out_of_scope or rep.branch_changed:
                c.status, c.note = "hors périmètre", rep.describe()[:500]
                self._alert(f"Candidat {c.engine} disqualifié après vérification.\n{rep.describe()}")
                return
            c.files = handoff.rel_files(snap)
            if v.exit_code != 0 or v.timed_out:
                c.status = "tests KO"
                return
            c.verify_ok = True
            state = wt / "STATE.md"
            st = state.read_text(encoding="utf-8", errors="replace") if state.exists() else ""
            note = None if handoff.engine_wrote_relay(st, task.id) else "le moteur n'a pas rédigé son bloc « Relais »"
            t = self.queue.get(task.id)
            handoff.append(wt, allowed_wt, handoff.entry(t, c.engine, "CANDIDAT VALIDE (compétition)", res.duration,
                                                          c.files, f"`{verify_cmd}` OK", note, mode="compete",
                                                          now=self.clock()))
            c.commit = commit_candidate(wt, task, c.engine, verify_cmd)
            if c.commit:
                stat = scope_guard.git(wt, "diff", "--shortstat", f"{c.commit}~1", c.commit, check=False)
                ins = re.search(r"(\d+) insertion", stat)
                dels = re.search(r"(\d+) deletion", stat)
                c.insertions, c.deletions = int(ins.group(1)) if ins else 0, int(dels.group(1)) if dels else 0
            c.valid, c.status = True, "valide"
        except Exception as exc:
            c.valid, c.status, c.note = False, "échec moteur", f"erreur interne : {exc}"[:300]

    # ---------- arbitrage ----------
    def _decide(self, cands, judge, task, pdir, use_sandbox, verify_cmd) -> tuple[str | None, str, str]:
        valid = [c for c in cands if c.valid]
        if not valid:
            return None, "aucun", "aucun candidat n'a passé le garde-fou et la vérification"
        if len(valid) == 1:
            return valid[0].engine, "seul candidat valide", f"{valid[0].engine} est le seul à passer tous les contrôles"
        ranked = grid_rank(valid)
        grid_reason = (f"grille : tests verts pour tous ; diff {ranked[0].diff_lines} lignes contre "
                       f"{ranked[1].diff_lines} ; durée {int(ranked[0].duration_s)} s contre {int(ranked[1].duration_s)} s")
        if not judge:
            return ranked[0].engine, "grille objective", grid_reason
        labels = {LABELS[i]: c.engine for i, c in enumerate(valid)}
        winner, why = self._ask_judge(judge, labels, valid, task, pdir, use_sandbox, verify_cmd)
        if winner:
            return winner, f"arbitre {judge}", why or "(sans motif)"
        return ranked[0].engine, "grille objective", f"verdict de l'arbitre {judge} illisible ou absent ; {grid_reason}"

    def _ask_judge(self, judge, labels, valid, task, pdir, use_sandbox, verify_cmd) -> tuple[str | None, str]:
        spec = self.registry.engines()[judge]
        parts = [
            "Tu es l'ARBITRE d'une compétition entre moteurs d'IA. Tu ne modifies AUCUN fichier : lecture seule.",
            f"Tâche #{task.id} : {task.title}\nConsigne :\n{task.prompt}",
            f"Tous les candidats ci-dessous ont passé le garde-fou de périmètre et la vérification `{verify_cmd}`.",
            "Critères, dans l'ordre : justesse vis-à-vis de la consigne, solidité des tests, simplicité et lisibilité "
            "du diff, absence de modifications superflues.",
        ]
        for lab, eng in labels.items():
            c = next(x for x in valid if x.engine == eng)
            diff = scope_guard.git(c.worktree, "diff", f"{c.commit}~1", c.commit, check=False) if c.commit else ""
            parts += [f"\n===== CANDIDAT {lab} — {len(c.files)} fichier(s), +{c.insertions} / -{c.deletions}, "
                      f"{int(c.duration_s)} s =====", diff[:DIFF_CHARS] or "(aucun changement)",
                      f"--- fin des tests ---\n{c.verify_tail[-600:]}"]
        parts.append('\nRéponds en terminant par UNE ligne JSON exactement de la forme : '
                     '{"gagnant": "A", "raisons": "en 2 à 4 phrases, en français"}')
        cmd, env, writable = engines_mod.build(spec, pdir)
        self.log(f"⚖️  arbitrage par {judge} (candidats anonymisés : {', '.join(labels)})")
        try:
            res = sandbox.run(cmd, cwd=str(pdir), env=env,
                              stdin_text=engines_mod.encode_prompt(spec, "\n".join(parts)),
                              timeout=JUDGE_TIMEOUT_S, sandbox=use_sandbox, writable=writable,
                              readonly=[str(pdir)], memory_max="1500M", unset=engines_mod.unset_env(spec))
        except Exception as exc:
            self.log(f"arbitre {judge} injoignable : {exc}")
            return None, ""
        text, _ = engines_mod.decode_output(spec, res.output)
        (self.cfg.logs_dir / self.project_id / f"tache-{task.id}-arbitrage-{judge}.log").write_text(text, encoding="utf-8")
        rl = quota.detect(text, res.exit_code, res.timed_out, now=self.clock())
        if rl:
            prev = self.queue.engine_limit(judge)
            strikes = (prev.strikes if prev else 0) + 1
            self.queue.set_engine_limit(judge, rl.resume_at or self.clock() + quota.backoff_seconds(strikes),
                                        rl.reason, strikes)
            return None, ""
        return parse_verdict(text, labels)


# ---------------------------------------------------------------- outils Git
def main_project_changes(snap) -> str:
    """Motif si le dossier principal a bougé depuis l'instantané (HEAD, branche, nouveaux fichiers modifiés)."""
    reasons = []
    if scope_guard.head(snap.path) != snap.head:
        reasons.append(f"HEAD {snap.head} → {scope_guard.head(snap.path)}")
    if scope_guard.current_branch(snap.path) != snap.branch:
        reasons.append(f"branche {snap.branch} → {scope_guard.current_branch(snap.path)}")
    new = sorted(scope_guard.porcelain(snap.path) - set(snap.dirty))
    if new:
        reasons.append("nouveaux changements : " + ", ".join(new[:10]))
    return " ; ".join(reasons)


def commit_candidate(wt: Path, task, engine: str, verify_cmd: str) -> str | None:
    g = scope_guard.git
    g(wt, "add", "-A")
    if not g(wt, "diff", "--cached", "--name-only").strip():
        return None
    g(wt, "-c", "user.name=Fidia Brain", "-c", "user.email=brain@srv2021161.local", "commit", "-q", "--no-verify",
      "-m", f"brain: tâche #{task.id} — {task.title} (candidat {engine})\n\nMoteur : {engine}\n"
            f"Vérification : {verify_cmd} (OK)\nCompétition Fidia Brain.")
    return scope_guard.head(wt)


def remove_worktree(pdir: Path, wt: Path, branch: str) -> None:
    if wt.exists():
        scope_guard.git(pdir, "worktree", "remove", "--force", str(wt), check=False)
        if wt.exists():
            shutil.rmtree(wt, ignore_errors=True)
    scope_guard.git(pdir, "worktree", "prune", check=False)
    if scope_guard.git(pdir, "branch", "--list", branch, check=False).strip():
        scope_guard.git(pdir, "branch", "-D", branch, check=False)


def cleanup(cfg: Config, pdir: Path, res: Result) -> None:
    for c in res.candidates:
        wt = Path(c.worktree)
        if not is_within(wt, cfg.worktrees_root):  # sécurité : ne jamais supprimer autre chose
            continue
        remove_worktree(pdir, wt, c.branch)


# ---------------------------------------------------------------- validation humaine
def accept(cfg: Config, project_id: str, task_id: int, engine: str, keep: bool = False, log=print) -> str:
    registry = Registry(cfg.registry_path)
    queue = Queue(cfg.db_path)
    path = result_path(cfg, project_id, task_id)
    if not path.exists():
        raise CompeteError(f"aucune compétition enregistrée pour {project_id} #{task_id}")
    res = Result.load(path)
    cand = next((c for c in res.candidates if c.engine == engine), None)
    if not cand or not cand.valid:
        raise CompeteError(f"« {engine} » n'est pas un candidat valide de cette compétition "
                           f"(valides : {', '.join(c.engine for c in res.candidates if c.valid) or 'aucun'})")
    project = registry.get(project_id)
    protected = registry.protected_paths()
    with single_worker_lock(cfg.lock_path):
        try:
            pdir, allowed = check_isolation(project, protected)
        except Exception as exc:
            raise CompeteError(f"isolement du projet non garanti : {exc}")
        dirty = scope_guard.porcelain(pdir)
        if dirty:
            raise CompeteError("le dossier du projet contient du travail non validé ("
                               + ", ".join(sorted(dirty)[:6]) + "). Pour le mettre de côté sans rien perdre : "
                               f"git -C {pdir} stash -u   puis relancez cette commande.")
        old = scope_guard.head(pdir)
        snap = scope_guard.project_snapshot(pdir)
        msg = f"brain: fusion du gagnant {engine} — tâche #{task_id} (compétition)"
        g = scope_guard.git
        g(pdir, "merge", "--ff-only", "-q", cand.branch, check=False)
        if scope_guard.head(pdir) == old:
            r = g(pdir, "-c", "user.name=Fidia Brain", "-c", "user.email=brain@srv2021161.local",
                  "merge", "--no-ff", "-q", "-m", msg, cand.branch, check=False)
            if scope_guard.head(pdir) == old:
                g(pdir, "merge", "--abort", check=False)
                raise CompeteError(f"fusion impossible (conflit avec la branche du projet) : {r.strip()[:300]}")
        rep = scope_guard.check(snap, allowed, {}, [])
        if rep.out_of_scope:
            g(pdir, "reset", "-q", "--hard", old)
            raise CompeteError("fusion annulée : fichiers hors périmètre — " + rep.describe())
        verify_cmd = (queue.get(task_id).verify_cmd if queue.get(task_id) else None) or project.get("verify_cmd")
        v = sandbox.run(["/bin/bash", "-c", verify_cmd], cwd=str(pdir), env={"HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1"},
                        timeout=int(project.get("verify_timeout_s", 1800)), sandbox=bool(project.get("sandbox", True)),
                        writable=allowed, readonly=[str(pdir / ".git")], memory_max=str(project.get("memory_max", "2500M")))
        if v.exit_code != 0 or v.timed_out:
            g(pdir, "reset", "-q", "--hard", old)
            raise CompeteError(f"fusion annulée : `{verify_cmd}` échoue après fusion (code {v.exit_code}).\n"
                               + v.output[-1500:])
        sha = scope_guard.head(pdir)
        queue.finish(task_id, "done", None)
        queue.event("task_done", f"#{task_id} validée par compétition — gagnant {engine} — commit {sha[:10]}",
                    project_id, task_id)
        try:
            metrics.Metrics(cfg.metrics_path).set_winner(project_id, int(task_id), engine)
        except Exception:
            pass
        if not keep:
            cleanup(cfg, pdir, res)
        path.rename(path.with_suffix(".accepte.json"))
        return sha


def abandon(cfg: Config, project_id: str, task_id: int) -> None:
    registry = Registry(cfg.registry_path)
    queue = Queue(cfg.db_path)
    path = result_path(cfg, project_id, task_id)
    if not path.exists():
        raise CompeteError(f"aucune compétition enregistrée pour {project_id} #{task_id}")
    res = Result.load(path)
    project = registry.get(project_id)
    with single_worker_lock(cfg.lock_path):
        cleanup(cfg, Path(project["path"]), res)
        t = queue.get(task_id)
        if t and t.status == "review":
            queue.set_status(task_id, "pending")
        queue.event("compete_abandon", f"#{task_id} compétition abandonnée", project_id, task_id)
        path.rename(path.with_suffix(".abandonne.json"))
