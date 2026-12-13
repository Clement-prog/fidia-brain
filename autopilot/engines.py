"""Moteurs d'IA déclarés dans projects.yaml (section `engines`).

Clés reconnues d'un moteur :
  cmd        : commande (placeholders {project_dir} et {model})
  model      : modèle utilisé (remplace {model} ; affiché par `./brain check-engines`)
  io         : « text » (défaut : prompt brut sur l'entrée standard, réponse brute)
               ou « stream-json » (Gemini CLI / agy : prompt en NDJSON, réponse dans l'événement « result »)
  env        : variables d'environnement ajoutées
  unset_env  : variables retirées hors enveloppe (ex. clés d'API qui court-circuiteraient l'abonnement)
  writable   : dossiers internes du moteur autorisés en écriture dans l'enveloppe
  version_cmd: commande de version (défaut : <binaire> --version)
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

PING_PROMPT = "Test de disponibilité de Fidia Brain. Réponds uniquement par le mot OK, sans utiliser d'outil."


def resolve_binary(cmd0: str) -> str | None:
    if os.sep in cmd0:
        return cmd0 if os.access(cmd0, os.X_OK) else None
    return shutil.which(cmd0)


def available(spec: dict) -> bool:
    cmd = spec.get("cmd") or []
    return bool(cmd) and resolve_binary(str(cmd[0])) is not None


def _fmt(spec: dict, project_dir) -> dict:
    return {"project_dir": str(project_dir), "model": str(spec.get("model") or "")}


def build(spec: dict, project_dir) -> tuple[list[str], dict, list[str]]:
    """Commande (placeholders remplacés), environnement, dossiers internes du moteur."""
    fmt = _fmt(spec, project_dir)
    cmd = [str(a).format(**fmt) for a in spec["cmd"]]
    env = {k: str(v).format(**fmt) for k, v in (spec.get("env") or {}).items()}
    writable = [str(Path(w)) for w in (spec.get("writable") or [])]
    return cmd, env, writable


def unset_env(spec: dict) -> list[str]:
    return [str(k) for k in (spec.get("unset_env") or [])]


def io_mode(spec: dict) -> str:
    return str(spec.get("io") or "text")


def encode_prompt(spec: dict, prompt: str) -> str:
    """Texte envoyé sur l'entrée standard du moteur."""
    if io_mode(spec) == "stream-json":
        # Format vérifié dans app.py (25/11/2026) : `agy -p` ignore l'entrée brute.
        return json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
    return prompt


def decode_output(spec: dict, raw: str) -> tuple[str, bool]:
    """(texte lisible, échec_détecté). En stream-json : réponse de l'événement « result », sinon l'erreur."""
    if io_mode(spec) != "stream-json":
        return raw, False
    result, other = None, []
    for line in (raw or "").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            if line.strip():
                other.append(line)
            continue
        if isinstance(ev, dict) and ev.get("event") == "result" and isinstance(ev.get("result"), dict):
            result = ev["result"]
    if result and result.get("response"):
        return str(result["response"]), False
    detail = (result or {}).get("error") or "\n".join(other[-40:]) or "aucune réponse du moteur"
    if isinstance(detail, dict):
        detail = detail.get("message") or json.dumps(detail, ensure_ascii=False)
    return f"[moteur sans réponse] {detail}", True


@dataclass
class EngineInfo:
    name: str
    installed: bool
    binary: str | None
    version: str | None
    model: str | None


def info(name: str, spec: dict, timeout: int = 20) -> EngineInfo:
    cmd = spec.get("cmd") or []
    binary = resolve_binary(str(cmd[0])) if cmd else None
    version = None
    if binary:
        vcmd = [str(a) for a in (spec.get("version_cmd") or [binary, "--version"])]
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDECODE", "CLAUDE_CODE_"))}
        env.update({k: str(v) for k, v in (spec.get("env") or {}).items()})
        try:
            r = subprocess.run(vcmd, capture_output=True, text=True, timeout=timeout, env=env,
                               stdin=subprocess.DEVNULL)
            lines = [ln.strip() for ln in (r.stdout + "\n" + r.stderr).splitlines() if ln.strip()]
            version = lines[0][:80] if lines else f"(code {r.returncode})"
        except (OSError, subprocess.TimeoutExpired) as exc:
            version = f"(illisible : {exc.__class__.__name__})"
    return EngineInfo(name, binary is not None, binary, version, spec.get("model"))
