"""Exécution d'une commande dans une enveloppe système (systemd-run).

Dans l'enveloppe : tout le disque est en LECTURE SEULE (ProtectSystem=strict), sauf
les chemins `writable` (allowed_paths du projet + dossiers internes du moteur) ;
les chemins `readonly` (ex. le .git du projet) restent verrouillés même s'ils sont
dans un chemin autorisé. Mémoire plafonnée, /tmp privé, durée maximale.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .config import WORKER_UNIT_PREFIX

BASE_PATH = "/root/.local/bin:/home/codex/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


@dataclass
class RunResult:
    exit_code: int
    output: str
    timed_out: bool
    duration: float


def systemd_available() -> bool:
    return (shutil.which("systemd-run") is not None and os.geteuid() == 0
            and Path("/run/systemd/system").exists())


def build_argv(cmd, cwd, env, writable, readonly, memory_max, timeout, unit, properties=()) -> list[str]:
    argv = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect", f"--unit={unit}",
            "-p", "ProtectSystem=strict", "-p", "PrivateTmp=yes",
            "-p", f"MemoryMax={memory_max}", "-p", "MemorySwapMax=0",
            "-p", f"RuntimeMaxSec={int(timeout) + 30}", "-p", "Nice=10",
            "-p", f"WorkingDirectory={cwd}"]
    for w in writable:
        argv += ["-p", f"ReadWritePaths=-{w}"]
    for r in readonly:
        argv += ["-p", f"ReadOnlyPaths=-{r}"]
    for prop in properties:          # ex. garde-fous du bac à sable « Essai de modèle »
        argv += ["-p", str(prop)]
    for k, v in env.items():
        argv += ["-E", f"{k}={v}"]
    return argv + ["--", *cmd]


def run(cmd, cwd, env=None, stdin_text=None, timeout=3600, sandbox=True,
        writable=(), readonly=(), memory_max="2500M", unset=(), properties=()) -> RunResult:
    env = dict(env or {})
    unit = None
    if sandbox:
        if not systemd_available():
            raise RuntimeError("enveloppe systemd-run indisponible (root + systemd requis) ; "
                               "mettre `sandbox: false` dans projects.yaml pour l'ignorer (déconseillé)")
        unit = f"{WORKER_UNIT_PREFIX}-{uuid.uuid4().hex[:10]}"
        full_env = {"PATH": BASE_PATH, "LANG": "C.UTF-8", "TERM": "dumb"}
        full_env.update(env)
        argv = build_argv(cmd, cwd, full_env, writable, readonly, memory_max, timeout, unit, properties)
        run_env = None
    else:
        argv = list(cmd)
        run_env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDECODE", "CLAUDE_CODE_"))}
        run_env.update(env)
        for k in unset:
            run_env.pop(k, None)

    t0 = time.time()
    proc = subprocess.Popen(argv, cwd=cwd, env=run_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=True)
    timed_out = False
    try:
        out, _ = proc.communicate(stdin_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        if unit:
            subprocess.run(["systemctl", "stop", f"{unit}.service"], capture_output=True, timeout=60)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        out, _ = proc.communicate()
    return RunResult(exit_code=proc.returncode if proc.returncode is not None else -9,
                     output=out or "", timed_out=timed_out, duration=time.time() - t0)


def parse_mb(value) -> int:
    """« 2500M », « 4G », « 1.5G », 2048 → mégaoctets."""
    v = str(value).strip().upper()
    mult = 1
    if v.endswith("G"):
        mult, v = 1024, v[:-1]
    elif v.endswith("M"):
        v = v[:-1]
    return int(float(v) * mult)
