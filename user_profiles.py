"""Profils utilisateurs partagés par les applications Fidia (`brain-voice-diag-1.0`, 12/12/2026).

Règle globale (Clément, 12/12/2026) :
  - pour Clément (« Clément », « Clem », profil par défaut), les applications utilisent automatiquement les moteurs,
    clés d'API et variables d'environnement déjà configurés sur le serveur : aucune clé à saisir, ni dans l'adresse,
    ni dans l'interface ; le modèle reste au choix ;
  - un autre utilisateur s'ajoute par quelques lignes dans `users.yaml` (même dossier) : nom affiché, alias,
    moteur et modèle par défaut, et, si besoin, le NOM d'une variable d'environnement qui porte sa clé dédiée
    (`api_key_env`). Une clé n'est jamais écrite en clair dans un fichier du projet.

Module autonome (bibliothèque standard + PyYAML facultatif) : réutilisable tel quel par Oral Trainer.
"""
from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

DEFAULT_FILE = Path(__file__).resolve().parent / "users.yaml"
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")

BUILTIN = {
    "default": "clement",
    "profiles": {
        "clement": {"display": "Clément", "aliases": ["clem", "clement", "clément"], "use_server_keys": True,
                    "default_engine": "gemini", "models": {}},
    },
}


class ProfileError(ValueError):
    pass


def _norm(name) -> str:
    s = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9-]", "", s)


def load(path: Path | None = None) -> dict:
    """Profils déclarés (users.yaml) ; repli sur le profil intégré de Clément si le fichier manque ou est illisible."""
    path = Path(path or os.environ.get("FIDIA_USERS_FILE") or DEFAULT_FILE)
    data = None
    try:
        import yaml  # noqa: PLC0415 — facultatif
        if path.is_file():
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — fichier illisible : le profil intégré prend le relais
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("profiles"), dict) or not data["profiles"]:
        data = BUILTIN
    profiles = {}
    for pid, p in data["profiles"].items():
        if not isinstance(p, dict):
            continue
        key = _norm(pid)
        if not key:
            continue
        profiles[key] = {
            "id": key,
            "display": str(p.get("display") or pid),
            "aliases": sorted({_norm(a) for a in (p.get("aliases") or []) if _norm(a)} | {key}),
            "use_server_keys": bool(p.get("use_server_keys", False)),
            "default_engine": str(p.get("default_engine") or "gemini"),
            "models": {str(k): str(v) for k, v in (p.get("models") or {}).items() if MODEL_RE.match(str(v))},
            "api_key_env": str(p.get("api_key_env") or "") if ENV_NAME_RE.match(str(p.get("api_key_env") or "")) else "",
        }
    default = _norm(data.get("default")) or "clement"
    if default not in profiles:
        default = next(iter(profiles))
    return {"default": default, "profiles": profiles}


def resolve(name=None, path: Path | None = None) -> dict:
    """Profil d'un utilisateur (nom ou alias, sans tenir compte des accents ni des majuscules).
    Nom vide → profil par défaut. Nom inconnu → ProfileError (aucun accès implicite aux clés du serveur)."""
    data = load(path)
    key = _norm(name)
    if not key:
        return dict(data["profiles"][data["default"]], is_default=True)
    for p in data["profiles"].values():
        if key in p["aliases"]:
            return dict(p, is_default=(p["id"] == data["default"]))
    raise ProfileError(f"utilisateur inconnu : {name!s:.40} (à déclarer dans users.yaml)")


def model_for(profile: dict, engine: str, requested=None) -> str | None:
    """Modèle retenu : celui demandé (s'il est bien formé), sinon celui du profil, sinon None (= réglage serveur)."""
    if requested:
        if not MODEL_RE.match(str(requested)):
            raise ProfileError("nom de modèle refusé (lettres, chiffres, . _ : - seulement)")
        return str(requested)
    return profile.get("models", {}).get(engine) or None


def engine_env(profile: dict, engine: str) -> dict:
    """Variables d'environnement à ajouter pour ce profil. Clément (clés du serveur) : rien à ajouter.
    Autre profil avec clé dédiée : la clé est lue dans la variable nommée par `api_key_env`, jamais dans un fichier."""
    if profile.get("use_server_keys"):
        return {}
    var = profile.get("api_key_env")
    if not var:
        raise ProfileError(f"le profil « {profile.get('display')} » n'a ni accès aux clés du serveur ni clé dédiée")
    value = os.environ.get(var)
    if not value:
        raise ProfileError(f"la clé dédiée du profil « {profile.get('display')} » est absente du serveur ({var})")
    target = {"gemini": "GEMINI_API_KEY", "claude": "ANTHROPIC_API_KEY", "codex": "OPENAI_API_KEY"}.get(engine)
    return {target: value} if target else {}


def public(profile: dict) -> dict:
    """Vue sans secret, pour l'interface (le nom de la variable de clé lui-même n'est pas exposé)."""
    return {"id": profile["id"], "display": profile["display"], "default_engine": profile["default_engine"],
            "models": dict(profile.get("models") or {}), "server_keys": bool(profile.get("use_server_keys")),
            "dedicated_key": bool(profile.get("api_key_env")), "is_default": bool(profile.get("is_default"))}


def listing(path: Path | None = None) -> dict:
    data = load(path)
    return {"ok": True, "default": data["default"],
            "profiles": [public(dict(p, is_default=(p["id"] == data["default"]))) for p in data["profiles"].values()]}
