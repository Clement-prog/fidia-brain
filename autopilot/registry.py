"""Registre des univers projet (projects.yaml)."""
from __future__ import annotations

import contextlib
import copy
import fcntl
import os
import re
from pathlib import Path

import yaml
from urllib.parse import urlsplit

ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,39}$")

HEADER = """\
# Registre des univers projet de Fidia Brain.
# Ce fichier est mis à jour par `./brain create-project` ; on peut l'éditer à la main avec prudence.
#  - defaults  : réglages appliqués à chaque projet, sauf s'il les redéfinit.
#  - engines   : moteurs d'IA (commande, environnement, dossiers internes autorisés en écriture).
#  - protected : chemins INTOUCHABLES (lecture seule pour le worker, contrôlés après chaque cycle).
#  - projects  : un univers par projet, sous /srv/projects/<id>, avec ses allowed_paths.
#  - console   : page web — agents proposés et inventaire des dossiers (label, description, status, url).
#                `status` y est un classement d'affichage, distinct du `status: active` des projets (autopilote).
"""


class RegistryError(Exception):
    pass


APP_LABEL_DEFAULT = "🌐 Ouvrir l'interface du projet"


def clean_app_url(url) -> str:
    """Adresse de l'interface d'un projet : http(s) uniquement, sans identifiants ni caractères invisibles.
    Chaîne vide = pas d'interface. Lève RegistryError sinon (ex. « javascript:… », « file:/… »)."""
    url = str(url or "").strip()
    if not url:
        return ""
    if len(url) > 300 or any(ord(ch) < 33 or ch in '<>"\\`' for ch in url):
        raise RegistryError("adresse refusée : 300 caractères au plus, sans espace ni caractère spécial")
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 — lève ValueError si le port est invalide
    except ValueError as exc:
        raise RegistryError(f"adresse illisible : {exc}") from exc
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise RegistryError("adresse refusée : elle doit commencer par https:// (ou http://) suivi d'un nom de site, "
                            "ex. https://fidia.cloud/oral/")
    if parts.username or parts.password:
        raise RegistryError("adresse refusée : jamais d'identifiant ni de mot de passe dans l'adresse")
    return url


def clean_app_label(label) -> str:
    label = " ".join(str(label or "").split())
    if len(label) > 60:
        raise RegistryError("libellé du bouton trop long (60 caractères au plus)")
    return label


def is_within(path, base) -> bool:
    p = Path(os.path.realpath(path))
    b = Path(os.path.realpath(base))
    return p == b or b in p.parents


class Registry:
    def __init__(self, path):
        self.path = Path(path)

    # ---------- lecture ----------
    def load(self) -> dict:
        if not self.path.exists():
            raise RegistryError(f"registre introuvable : {self.path}")
        data = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        data.setdefault("defaults", {})
        data.setdefault("engines", {})
        data.setdefault("protected", [])
        data["projects"] = data.get("projects") or []
        return data

    def projects(self) -> list[dict]:
        data = self.load()
        return [self._merge(data, p) for p in data["projects"]]

    def get(self, project_id: str) -> dict:
        data = self.load()
        for p in data["projects"]:
            if p.get("id") == project_id:
                return self._merge(data, p)
        raise RegistryError(f"projet inconnu au registre : {project_id}")

    def protected_paths(self) -> list[str]:
        return [str(e["path"]) if isinstance(e, dict) else str(e) for e in self.load()["protected"]]

    def engines(self) -> dict:
        return self.load()["engines"]

    @staticmethod
    def _merge(data: dict, project: dict) -> dict:
        merged = copy.deepcopy(data.get("defaults", {}))
        merged.update(copy.deepcopy(project))
        merged.setdefault("allowed_paths", [project.get("path")])
        merged.setdefault("branch", f"brain/{project.get('id')}")
        merged.setdefault("status", "active")
        merged["app_url"] = str(merged.get("app_url") or "")
        merged["app_label"] = str(merged.get("app_label") or APP_LABEL_DEFAULT)
        return merged

    # ---------- écriture (verrou + écriture atomique) ----------
    @contextlib.contextmanager
    def edit(self):
        lock = self.path.with_suffix(self.path.suffix + ".lock")
        with open(lock, "w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            data = self.load()
            yield data
            self.save(data)

    def save(self, data: dict) -> None:
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        body = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=110)
        tmp.write_text(HEADER + "\n" + body, encoding="utf-8")
        os.replace(tmp, self.path)


def check_not_protected(path, protected: list[str]) -> None:
    """Lève RegistryError si `path` recoupe un chemin protégé (dans un sens ou dans l'autre)."""
    for prot in protected:
        if is_within(path, prot) or is_within(prot, path):
            raise RegistryError(f"{path} recoupe le chemin protégé {prot}")
