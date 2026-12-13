"""Runner autonome : boucle à contexte frais, un seul worker à la fois.

Un cycle = une tâche, un moteur d'IA neuf (aucun historique de conversation),
puis : détection de quota → garde-fou de périmètre → commande de vérification
→ commit sur la branche du projet si tout est vert.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import engines as engines_mod
from . import estimate, handoff, metrics, quota, sandbox, scope_guard
from .config import SACRED_END, SACRED_MARGIN_S, SACRED_START, TZ, Config
from .registry import Registry, check_not_protected
from .taskqueue import Queue, Task

MAX_DOC_CHARS = 12000
SLEEP_CHUNK_S = 30


class RunnerBusy(Exception):
    pass


# ---------------------------------------------------------------- verrou du worker unique
@contextlib.contextmanager
def single_worker_lock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        raise RunnerBusy("un runner tourne déjà (1 seul worker autorisé à la fois)")
    try:
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()
        yield
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


def runner_pid(lock_path: Path) -> int | None:
    """PID du runner actif, ou None si aucun runner ne tient le verrou."""
    if not lock_path.exists():
        return None
    with open(lock_path, "a+") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fh.seek(0)
            txt = fh.read().strip()
            return int(txt) if txt.isdigit() else -1
        fcntl.flock(fh, fcntl.LOCK_UN)
    return None


# ---------------------------------------------------------------- créneau sacré
def sacred_window(now_ts: float) -> tuple[bool, float, float]:
    """(dans le créneau ?, secondes avant la fin du créneau, secondes avant le prochain début)."""
    now = datetime.fromtimestamp(now_ts, TZ)
    start = now.replace(hour=SACRED_START[0], minute=SACRED_START[1], second=0, microsecond=0)
    end = now.replace(hour=SACRED_END[0], minute=SACRED_END[1], second=0, microsecond=0)
    if now >= start:  # après 23:25 : fin le lendemain
        return True, (end + timedelta(days=1) - now).total_seconds(), 0.0
    if now < end:  # avant 01:20
        return True, (end - now).total_seconds(), 0.0
    return False, 0.0, (start - now).total_seconds()


def fmt_ts(ts: float | None) -> str:
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts, TZ).strftime("%d/%m %H:%M:%S")


# ---------------------------------------------------------------- isolement
# brain-voice-diag-1.0 : Fidia Brain peut être son propre projet (`self_project: true` dans projects.yaml).
# Son dossier reste dans la liste `protected` pour tous les AUTRES projets ; seul ce projet le voit retiré.
SELF_RESTART_UNIT = "fidia-brain"
SELF_RESTART_DELAY_S = 3
SELF_RESTART_TRIGGERS = ("app.py", "index.html", "autopilot/")
SELF_READONLY_DEFAULT = (".git", "var", "projects.yaml", "projects.yaml.lock", "ops", "history", "brain")
SELF_WRITABLE_EXTRA = ("var/tests",)   # les tests de Brain y créent leurs dossiers temporaires


def is_self_project(project: dict) -> bool:
    return bool(project.get("self_project"))


def effective_protected(project: dict, protected: list[str]) -> list[str]:
    """Chemins protégés vus par un projet : pour le projet « Brain lui-même », son propre dossier est retiré
    (et lui seul) ; Horizon et les autres dépôts restent protégés."""
    if not is_self_project(project):
        return list(protected)
    pdir = os.path.realpath(project["path"])
    return [p for p in protected if os.path.realpath(p) != pdir]


def sandbox_paths(project: dict, pdir: Path, allowed: list[str]) -> tuple[list[str], list[str]]:
    """(chemins ouverts en écriture dans l'enveloppe, chemins verrouillés). Projet ordinaire : allowed_paths et
    .git verrouillé. Projet « Brain lui-même » : le dossier entier (écritures atomiques des éditeurs) mais .git,
    var/ (file des missions), projects.yaml, ops/, history/ verrouillés ; le garde-fou de périmètre vérifie ensuite
    fichier par fichier que seuls les allowed_paths ont changé."""
    if not is_self_project(project):
        return list(allowed), [str(pdir / ".git")]
    ro = [str(pdir / r) for r in (project.get("readonly_paths") or SELF_READONLY_DEFAULT)]
    if str(pdir / ".git") not in ro:
        ro.append(str(pdir / ".git"))
    rw = [str(pdir)] + [str(pdir / w) for w in SELF_WRITABLE_EXTRA]
    return rw, ro


def check_isolation(project: dict, protected: list[str]) -> tuple[Path, list[str]]:
    """Préconditions d'isolement : dossier hors zones protégées, allowed_paths dans le projet, bonne branche.

    Lève une exception si l'une d'elles n'est pas garantie. Retourne (dossier, allowed_paths).
    """
    pdir = Path(project["path"])
    allowed = [str(a) for a in project.get("allowed_paths") or [str(pdir)]]
    protected = effective_protected(project, protected)
    check_not_protected(pdir, protected)
    for a in allowed:
        check_not_protected(a, protected)
        if not scope_guard.is_within(a, pdir):
            raise ValueError(f"allowed_path {a} hors du dossier du projet")
    if not pdir.is_dir() or not scope_guard.is_git_repo(pdir):
        raise ValueError(f"{pdir} n'est pas un dépôt Git de projet")
    branch = scope_guard.current_branch(pdir)
    if branch != project["branch"]:
        raise ValueError(f"branche courante « {branch} » ≠ branche du projet « {project['branch']} »")
    return pdir, allowed


def needs_self_restart(changed: list[str]) -> bool:
    return any(f == t or (t.endswith("/") and f.startswith(t)) for f in changed for t in SELF_RESTART_TRIGGERS)


def self_restart_command() -> list[str]:
    return ["sh", "-c", f"nohup sh -c 'sleep {SELF_RESTART_DELAY_S} && systemctl restart {SELF_RESTART_UNIT}' "
                        ">/dev/null 2>&1 &"]


def task_category(task: Task) -> str:
    return metrics.classify(f"{task.title}\n{task.prompt}")


# ---------------------------------------------------------------- runner
class Runner:
    def __init__(self, cfg: Config, project: str | None = None, until_empty: bool = False,
                 clock=time.time, sleep=time.sleep, log=None, idle_sleep: int = 60,
                 max_cycles: int | None = None, respect_sacred: bool = True):
        self.cfg = cfg
        cfg.ensure()
        self.registry = Registry(cfg.registry_path)
        self.queue = Queue(cfg.db_path, clock=clock)
        self.project = project
        self.until_empty = until_empty
        self.clock = clock
        self._sleep_fn = sleep
        self._log_fn = log
        self.idle_sleep = idle_sleep
        self.max_cycles = max_cycles
        self.respect_sacred = respect_sacred
        self.cycles = 0
        self.metrics = metrics.Metrics(cfg.metrics_path, clock=clock)

    def record(self, engine, task: Task, outcome: str, duration: float) -> None:
        try:
            self.metrics.record(engine, task_category(task), outcome, attempt=task.attempts, duration_s=duration,
                                project=task.project_id, task_id=task.id)
        except Exception as exc:  # une métrique ne doit jamais faire tomber le runner
            self.log(f"ℹ️  métrique non enregistrée : {exc}")

    # ---------- journal ----------
    def log(self, msg: str) -> None:
        line = f"[{fmt_ts(self.clock())}] {msg}"
        with open(self.cfg.logs_dir / "runner.log", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        if self._log_fn:
            self._log_fn(line)

    def alert(self, msg: str, project_id=None, task_id=None) -> None:
        with open(self.cfg.alerts_path, "a", encoding="utf-8") as fh:
            fh.write(f"\n## {fmt_ts(self.clock())} — projet {project_id or '—'} · tâche #{task_id or '—'}\n{msg}\n")
        self.queue.event("alert", msg, project_id, task_id)
        self.log("🚨 ALERTE : " + msg.replace("\n", " | "))

    def stop_requested(self) -> bool:
        return self.cfg.stop_path.exists()

    def sleep(self, seconds: float, reason: str) -> None:
        self.log(f"⏸  pause {int(seconds)} s — {reason}")
        self.queue.kv_set("runner_activity", f"en pause jusqu'au {fmt_ts(self.clock() + seconds)} — {reason}")
        end = self.clock() + seconds
        while not self.stop_requested():
            remaining = end - self.clock()
            if remaining <= 0:
                break
            self._sleep_fn(min(SLEEP_CHUNK_S, remaining))

    # ---------- boucle ----------
    def run(self) -> str:
        with single_worker_lock(self.cfg.lock_path):
            with contextlib.suppress(FileNotFoundError):
                self.cfg.stop_path.unlink()
            recovered = self.queue.recover_running()
            self.log(f"▶  runner démarré (pid {os.getpid()}, projet : {self.project or 'tous'})"
                     + (f" — {recovered} tâche(s) interrompue(s) remise(s) en attente" if recovered else ""))
            self.queue.event("runner_start", f"pid {os.getpid()}")
            reason = "stop"
            try:
                reason = self._loop()
            finally:
                self.queue.kv_set("runner_activity", f"arrêté ({reason}) le {fmt_ts(self.clock())}")
                self.queue.event("runner_stop", reason)
                self.log(f"■  runner arrêté ({reason})")
                with contextlib.suppress(FileNotFoundError):
                    self.cfg.stop_path.unlink()
            return reason

    def _loop(self) -> str:
        while True:
            if self.stop_requested():
                return "arrêt demandé"
            if self.max_cycles is not None and self.cycles >= self.max_cycles:
                return "nombre de cycles atteint"

            if self.respect_sacred:
                inside, until_end, until_start = sacred_window(self.clock())
                if inside or until_start < SACRED_MARGIN_S:
                    self.sleep(until_end if inside else until_start + 1, "créneau sacré 23:25–01:20 Paris")
                    continue

            if self.queue.kv_get("self_restart_pending"):
                self.queue.kv_set("self_restart_pending", None)
                self.restart_launcher(self_restart_command())
                self.queue.event("self_restart", "redémarrage reporté de fidia-brain effectué après le créneau")

            pause_until = float(self.queue.kv_get("pause_until", 0) or 0)
            if pause_until > self.clock():
                self.sleep(pause_until - self.clock(), "quota atteint sur tous les moteurs")
                continue
            self.queue.kv_set("pause_until", None)

            task = self.queue.next(self._active_project_ids())
            if not task:
                if self.until_empty:
                    return "file vide"
                self.queue.kv_set("runner_activity", f"en attente de tâches (depuis {fmt_ts(self.clock())})")
                self._sleep_fn(self.idle_sleep)
                continue

            self.cycles += 1
            outcome = self.run_cycle(task)
            if outcome == "halt":
                return "garde-fou déclenché (voir ALERTES.md)"

    def _active_project_ids(self) -> list[str]:
        ids = []
        for p in self.registry.projects():
            if p.get("status", "active") != "active":
                continue
            if self.project and p["id"] != self.project:
                continue
            ids.append(p["id"])
        return ids

    # ---------- moteurs ----------
    def pick_engine(self, project: dict):
        specs = self.registry.engines()
        soonest, any_installed = None, False
        for name in project.get("engines", []):
            spec = specs.get(name)
            if not spec or not engines_mod.available(spec):
                continue
            any_installed = True
            lim = self.queue.engine_limit(name)
            if lim and lim.resume_at > self.clock():
                soonest = lim.resume_at if soonest is None else min(soonest, lim.resume_at)
                continue
            return name, spec, None
        return None, None, (soonest if any_installed else None)

    # ---------- cycle ----------
    def run_cycle(self, task: Task) -> str:
        try:
            project = self.registry.get(task.project_id)
        except Exception as exc:
            self.queue.finish(task.id, "blocked", f"projet introuvable : {exc}")
            return "blocked"
        protected = effective_protected(project, self.registry.protected_paths())
        try:
            pdir, allowed = check_isolation(project, protected)
        except Exception as exc:
            self.alert(f"Isolement du projet non garanti, runner arrêté : {exc}", task.project_id, task.id)
            return "halt"
        if is_self_project(project):
            dirty = sorted(scope_guard.porcelain(pdir))
            if dirty:   # un travail humain en cours serait mêlé au commit du robot : on n'y touche pas
                self.queue.finish(task.id, "blocked", "Fidia Brain a des modifications non enregistrées "
                                  f"({', '.join(dirty[:8])}) : enregistrez-les (commit) puis relancez la mission.")
                self.log(f"🧱 tâche #{task.id} bloquée : dossier de Fidia Brain non propre")
                return "blocked"

        name, spec, soonest = self.pick_engine(project)
        if name is None:
            if soonest:
                self.queue.kv_set("pause_until", soonest)
                self.log(f"⏳ tous les moteurs de « {task.project_id} » sont limités ; reprise prévue le {fmt_ts(soonest)}")
                return "paused"
            self.queue.finish(task.id, "blocked", "aucun moteur d'IA installé parmi : " + ", ".join(project.get("engines", [])))
            self.alert(f"Aucun moteur disponible pour le projet {task.project_id}", task.project_id, task.id)
            return "blocked"

        task_timeout, verify_timeout = estimate.task_timeouts(project, task.duration_est, bool(task.long_task))
        budget = task_timeout
        if self.respect_sacred:
            _, _, until_start = sacred_window(self.clock())
            budget = int(min(task_timeout, until_start - 60))
        use_sandbox = bool(project.get("sandbox", True))
        memory_max = str(project.get("memory_max", "2500M"))
        max_attempts = int(project.get("max_attempts", 3))

        previous_engine = task.engine_used
        self.queue.claim(task.id, name)
        task = self.queue.get(task.id)
        self.queue.kv_set("runner_activity", f"tâche #{task.id} « {task.title} » ({task.project_id}) — moteur {name}, "
                                             f"tentative {task.attempts}/{max_attempts}, depuis {fmt_ts(self.clock())}")
        self.log(f"🔧 tâche #{task.id} « {task.title} » [{task.project_id}] — moteur {name} — "
                 f"tentative {task.attempts}/{max_attempts}"
                 + (f" — ⏳ tâche longue ({task.duration_est or '30 min'}) : délai {estimate.fmt_duration(budget)}"
                    if task.long_task else ""))

        snap = scope_guard.project_snapshot(pdir)
        prot_before = scope_guard.protected_snapshot(protected)
        prompt = self.build_prompt(project, task, max_attempts, previous_engine=previous_engine)
        cmd, env, engine_writable = engines_mod.build(spec, pdir)
        sb_writable, sb_readonly = sandbox_paths(project, pdir, allowed)
        logfile = self.cfg.logs_dir / task.project_id / f"tache-{task.id}-essai-{task.attempts}.log"
        logfile.parent.mkdir(parents=True, exist_ok=True)

        try:
            res = sandbox.run(cmd, cwd=str(pdir), env=env, stdin_text=engines_mod.encode_prompt(spec, prompt),
                              timeout=budget, sandbox=use_sandbox, writable=sb_writable + engine_writable,
                              readonly=sb_readonly, memory_max=memory_max,
                              unset=engines_mod.unset_env(spec))
        except Exception as exc:
            self.queue.requeue(task.id, count_attempt=False, error=f"lancement impossible : {exc}")
            self.alert(f"Lancement du moteur {name} impossible : {exc}", task.project_id, task.id)
            return "halt"
        text, no_answer = engines_mod.decode_output(spec, res.output)
        res.output = text
        if no_answer and res.exit_code == 0:
            res.exit_code = 1
        logfile.write_text(f"$ moteur {name} (code {res.exit_code}, {int(res.duration)} s"
                           f"{', délai dépassé' if res.timed_out else ''})\n\n{res.output}", encoding="utf-8")

        # 1) Garde-fou de périmètre (toujours, même si le moteur a échoué).
        if self._guard(snap, allowed, prot_before, protected, task, use_sandbox, "après le moteur") == "halt":
            return "halt"

        # 2) Quota / débit.
        rl = quota.detect(res.output, res.exit_code, res.timed_out, now=self.clock())
        if rl:
            prev = self.queue.engine_limit(name)
            strikes = (prev.strikes if prev else 0) + 1
            resume = rl.resume_at or (self.clock() + quota.backoff_seconds(strikes))
            self.queue.set_engine_limit(name, resume, rl.reason, strikes)
            self.record(name, task, "rate_limited", res.duration)
            self._relay(pdir, allowed, snap, task, name, "INTERROMPUE (quota) — travail partiel non validé",
                        res.duration, None, f"moteur suspendu jusqu'au {fmt_ts(resume)} ; le moteur suivant reprend ici")
            self.queue.requeue(task.id, count_attempt=False)
            self.queue.event("rate_limited", f"{name} : {rl.reason} — reprise {fmt_ts(resume)}", task.project_id, task.id)
            self.log(f"⛔ quota/débit atteint sur {name} ({rl.reason}) — moteur suspendu jusqu'au {fmt_ts(resume)} ; "
                     "tâche remise en file sans pénalité")
            return "rate_limited"
        lim = self.queue.engine_limit(name)
        if lim:
            self.queue.clear_engine_limit(name)

        if res.timed_out and budget < task_timeout:
            self.queue.requeue(task.id, count_attempt=False, error="interrompue avant le créneau sacré")
            self.log(f"🌙 tâche #{task.id} interrompue avant le créneau sacré ; reprise après 01:20")
            return "requeued"

        if res.timed_out or res.exit_code != 0:
            why = "délai dépassé" if res.timed_out else f"code de sortie {res.exit_code}"
            self.record(name, task, "fail", res.duration)
            return self._fail(task, max_attempts, f"Le moteur {name} a échoué ({why}).\n{res.output[-3000:]}")

        # 3) Contrat de preuve : commande de vérification.
        verify_cmd = task.verify_cmd or project.get("verify_cmd")
        if not verify_cmd:
            self.record(name, task, "fail", res.duration)
            return self._fail(task, max_attempts, "aucune verify_cmd définie : validation impossible")
        v = sandbox.run(["/bin/bash", "-c", verify_cmd], cwd=str(pdir), env={"HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1"},
                        timeout=verify_timeout, sandbox=use_sandbox,
                        writable=sb_writable, readonly=sb_readonly, memory_max=memory_max)
        with open(logfile, "a", encoding="utf-8") as fh:
            fh.write(f"\n\n$ verify_cmd : {verify_cmd} (code {v.exit_code})\n{v.output}")
        if self._guard(snap, allowed, prot_before, protected, task, use_sandbox, "après la vérification") == "halt":
            return "halt"
        if v.exit_code != 0 or v.timed_out:
            self.record(name, task, "fail", res.duration)
            return self._fail(task, max_attempts,
                              f"La vérification `{verify_cmd}` a échoué (code {v.exit_code}).\n{v.output[-3000:]}")

        # 4) Relais inter-moteurs (bloc factuel dans STATE.md), puis commit sur la branche du projet.
        state_txt = (pdir / "STATE.md").read_text(encoding="utf-8", errors="replace") if (pdir / "STATE.md").exists() else ""
        note = None if handoff.engine_wrote_relay(state_txt, task.id) else (
            "le moteur n'a pas rédigé son bloc « Relais » ; fin de son compte rendu : "
            + " ".join(res.output.strip().split())[-500:])
        self._relay(pdir, allowed, snap, task, name, "VALIDÉE", res.duration, f"`{verify_cmd}` OK", note)
        self.record(name, task, "done", res.duration)
        changed = handoff.rel_files(snap, limit=10_000) if is_self_project(project) else []
        sha = self._commit(pdir, task, name, verify_cmd)
        self.queue.finish(task.id, "done", None)
        if sha and is_self_project(project):
            self.restart_self(changed, task)
        self.queue.event("task_done", f"#{task.id} validée par `{verify_cmd}`" + (f" — commit {sha[:10]}" if sha else ""),
                         task.project_id, task.id)
        self.log(f"✅ tâche #{task.id} validée (vérification OK)" + (f", commit {sha[:10]}" if sha else ", aucun fichier changé"))
        return "done"

    # ---------- Fidia Brain lui-même : redémarrage détaché ----------
    def restart_self(self, changed: list[str], task: Task) -> str:
        """Après une mission validée de Brain qui touche app.py, index.html ou autopilot/ : redémarrage de la console
        `fidia-brain` 3 s plus tard, dans un processus détaché (le robot ne se coupe pas pendant l'écriture ; il tourne
        d'ailleurs dans sa propre unité). Jamais pendant le créneau protégé 23:25–01:20."""
        if not needs_self_restart(changed):
            return "inutile"
        inside, _, until_start = sacred_window(self.clock())
        if inside or until_start < SELF_RESTART_DELAY_S + 60:
            self.queue.kv_set("self_restart_pending", task.id)
            self.queue.event("self_restart_deferred", "redémarrage de fidia-brain reporté après 01:20 (créneau protégé)",
                             task.project_id, task.id)
            self.log("🌙 redémarrage de fidia-brain reporté : créneau protégé 23:25–01:20")
            return "reporté"
        self.restart_launcher(self_restart_command())
        self.queue.kv_set("self_restart_pending", None)
        self.queue.event("self_restart", f"redémarrage de {SELF_RESTART_UNIT} dans {SELF_RESTART_DELAY_S} s",
                         task.project_id, task.id)
        self.log(f"🔁 {SELF_RESTART_UNIT} redémarre dans {SELF_RESTART_DELAY_S} s (mission #{task.id} validée)")
        return "lancé"

    @staticmethod
    def restart_launcher(cmd: list[str]) -> None:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)

    def _relay(self, pdir, allowed, snap, task, engine, status, duration, verify, note=None) -> None:
        try:
            files = handoff.rel_files(snap)
            block = handoff.entry(task, engine, status, duration, files, verify, note, now=self.clock())
            handoff.append(pdir, allowed, block)
        except Exception as exc:
            self.log(f"ℹ️  relais STATE.md non écrit : {exc}")

    def _guard(self, snap, allowed, prot_before, protected, task, use_sandbox, when) -> str | None:
        report = scope_guard.check(snap, allowed, prot_before, protected)
        if report.out_of_scope or report.branch_changed:
            self.queue.finish(task.id, "blocked", "garde-fou : " + report.describe())
            self.alert(f"Garde-fou de périmètre ({when}) — tâche bloquée, aucun commit, runner arrêté.\n"
                       f"{report.describe()}\nLes fichiers sont laissés en place pour inspection.",
                       task.project_id, task.id)
            return "halt"
        if report.protected:
            if use_sandbox:
                # L'enveloppe interdisait toute écriture du worker dans ces dépôts : origine externe (autre session).
                self.queue.event("protected_external_change", report.describe(), task.project_id, task.id)
                self.log(f"ℹ️  changement dans un dépôt protégé pendant le cycle ({when}), hors worker "
                         f"(écriture impossible dans l'enveloppe) : {report.describe()}")
            else:
                self.queue.finish(task.id, "blocked", "garde-fou : " + report.describe())
                self.alert(f"Dépôt protégé modifié pendant le cycle ({when}) sans enveloppe système — runner arrêté.\n"
                           f"{report.describe()}", task.project_id, task.id)
                return "halt"
        return None

    def _fail(self, task: Task, max_attempts: int, error: str) -> str:
        if task.attempts >= max_attempts:
            self.queue.finish(task.id, "blocked", error)
            self.queue.event("task_blocked", f"#{task.id} bloquée après {task.attempts} tentative(s)", task.project_id, task.id)
            self.log(f"🧱 tâche #{task.id} BLOQUÉE après {task.attempts} tentative(s) — intervention humaine requise")
            return "blocked"
        self.queue.requeue(task.id, count_attempt=True, error=error)
        self.queue.event("task_retry", f"#{task.id} échec tentative {task.attempts}", task.project_id, task.id)
        self.log(f"↻  tâche #{task.id} échouée (tentative {task.attempts}/{max_attempts}) — nouvel essai avec le motif")
        return "retry"

    def _commit(self, pdir: Path, task: Task, engine: str, verify_cmd: str) -> str | None:
        g = scope_guard.git
        g(pdir, "add", "-A")
        if not g(pdir, "diff", "--cached", "--name-only").strip():
            return None
        msg = (f"brain: tâche #{task.id} — {task.title}\n\nMoteur : {engine}\n"
               f"Vérification : {verify_cmd} (OK)\nValidé par le runner Fidia Brain.")
        g(pdir, "-c", "user.name=Fidia Brain", "-c", "user.email=brain@srv2021161.local",
          "commit", "-q", "--no-verify", "-m", msg)
        return scope_guard.head(pdir)

    def build_prompt(self, project: dict, task: Task, max_attempts: int, previous_engine: str | None = None,
                     include_partial: bool = True) -> str:
        return build_prompt(project, task, max_attempts, previous_engine, include_partial)


def build_prompt(project: dict, task: Task, max_attempts: int, previous_engine: str | None = None,
                 include_partial: bool = True) -> str:
    pdir = Path(project["path"])

    def doc(name):
        p = pdir / name
        return p.read_text(encoding="utf-8", errors="replace")[:MAX_DOC_CHARS] if p.exists() else "(absent)"

    allowed = "\n".join(f"  - {a}" for a in project.get("allowed_paths") or [str(pdir)])
    verify = task.verify_cmd or project.get("verify_cmd")
    parts = [
        f"Tu es un agent autonome de Fidia Brain. Tu travailles UNIQUEMENT sur le projet « {project.get('title', project['id'])} » "
        f"dans {pdir}.",
        "Contexte frais : tu n'as aucune mémoire des cycles précédents ; la mémoire du projet est STATE.md.",
        "RÈGLES ABSOLUES :",
        f"- N'écris QUE sous :\n{allowed}",
        ("- Tu modifies Fidia Brain lui-même : ni var/ (file des missions), ni projects.yaml, ni ops/, ni .git ; "
         "ne redémarre aucun service (le runner redémarre fidia-brain après validation). N'interviens jamais dans "
         "/srv/fidia-horizon ni aucun autre projet. Toute écriture hors périmètre est bloquée et fait échouer la tâche."
         if is_self_project(project) else
         "- N'interviens jamais dans /srv/fidia-horizon, /srv/fidia-brain ni aucun autre projet ou service "
         "(fichiers, configuration, ports, données). Toute écriture hors périmètre est bloquée et fait échouer la tâche."),
        "- Ne fais aucun commit et ne change pas de branche : le runner commite après vérification.",
        "- N'installe rien au niveau système, n'ouvre aucun port durable, aucun secret dans les fichiers.",
        "- Termine en mettant à jour STATE.md : cocher ce qui est fait et vérifié, réécrire la « Prochaine étape exacte », "
        "ajouter une ligne datée au journal.",
        handoff.instructions(task.id),
        f"CONTRAT DE PREUVE : la tâche ne sera validée que si `{verify}` réussit (code 0) depuis {pdir}. "
        "Lance-la toi-même avant de terminer.",
        "", "=== PROJECT.md ===", doc("PROJECT.md"),
        "", "=== STATE.md ===", doc("STATE.md"),
        "", f"=== TÂCHE #{task.id} (tentative {task.attempts}/{max_attempts}) : {task.title} ===", task.prompt,
    ]
    if task.duration_est:
        parts += ["", f"Durée estimée : {task.duration_est}"
                  + (f" ({task.duration_why})" if task.duration_why else "")
                  + (" — mode « Tâche longue » : prends le temps de terminer proprement, tests compris."
                     if task.long_task else "")]
    partial = handoff.partial_work(pdir) if include_partial else None
    if partial:
        parts += ["", "=== TRAVAIL EN COURS NON VALIDÉ (à reprendre, pas à refaire) ===",
                  (f"Laissé par le moteur {previous_engine} (coupé par un quota ou en échec). " if previous_engine else "")
                  + "Inspecte ces fichiers et poursuis à partir d'eux ; le relais de STATE.md donne le contexte.",
                  partial]
    if task.last_error and task.attempts > 1:
        parts += ["", "=== ÉCHEC DE LA TENTATIVE PRÉCÉDENTE (à corriger en priorité) ===", task.last_error[-4000:]]
    parts += ["", "Termine par un court compte rendu en français : ce qui a été fait et les preuves (tests lancés)."]
    return "\n".join(parts)
