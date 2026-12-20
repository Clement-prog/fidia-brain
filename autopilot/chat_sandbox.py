"""Enveloppe du chat Carbon et de la lecture des PDF (liste blanche, 20/12/2026).

Principe : rien du serveur n'est visible, sauf ce qui est monté ici. Contrairement à autopilot.sandbox (disque
entier visible, compte root), l'agent a :
  - une racine vide (RootDirectory), avec /usr, les dossiers de l'inventaire et les pièces jointes en RO ;
  - un compte temporaire (DynamicUser), avec un seul privilège : lire des fichiers (CAP_DAC_READ_SEARCH, car
    plusieurs dossiers de l'inventaire sont fermés aux autres comptes) ; open_by_handle_at, qui permettrait de
    sortir de la racine avec ce privilège, est interdit ;
  - les secrets, bases et dossiers privés de l'inventaire masqués (InaccessiblePaths, liste refaite à chaque tour) ;
  - aucun accès réseau vers le serveur lui-même ni vers les réseaux privés, Internet seulement (API Gemini) ;
  - un dossier personnel jetable en mémoire : réglages propres, copie du jeton de connexion, rien ne revient au disque.

À NE PAS FAIRE : remplacer RootDirectory par « TemporaryFileSystem=/ ». systemd 255 l'ignore sans erreur, et tout
le disque redevient lisible (constaté le 20/12/2026).
"""
from __future__ import annotations

import fnmatch
import ipaddress
import json
import os
import re
import subprocess
from pathlib import Path

from .sandbox import systemd_available  # noqa: F401 — réexporté pour app.py et chat_ingest.py

RUNTIME_DIR = Path("/run/fidia-brain-chat")      # en mémoire (tmpfs), recréé après un redémarrage du serveur
TOKEN_FILE = Path("/root/.gemini/antigravity-cli/antigravity-oauth-token")
UPSTREAM_RESOLV = Path("/run/systemd/resolve/resolv.conf")
UPLOAD_MOUNT = "/pieces-jointes"
BRAIN_PORT = 9144
GUARD_EXIT = 97

# Réseaux jamais joignables ; les adresses propres du serveur s'y ajoutent à chaque lancement.
DENIED_NETS = ("127.0.0.0/8", "::1/128", "0.0.0.0/8", "169.254.0.0/16", "fe80::/10", "224.0.0.0/4", "ff00::/8",
               "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7")

# Dossiers masqués en entier, où qu'ils soient dans l'inventaire (les dépendances installées aussi : jamais parcourues).
# Les sauvegardes en font partie : une ancienne copie de réglages contient souvent une clé encore valable.
MASKED_DIRS = {".git", ".ssh", ".gnupg", ".aws", ".docker", ".codex", ".gemini", ".claude", "vault", "userdb",
               "brain_queue", "chat_uploads", "node_modules", ".venv", "venv", "backup", "backups", "systemd-bak"}
MASKED_FILES = (".env*", "*.env", "*.env.*", "*.pem", "*.pem.*", "*.key", "*.key.*", "*.p12", "*.pfx", "*.jks", "*.kdbx",
                "id_rsa*", "id_dsa*", "id_ed25519*", "id_ecdsa*", ".pgpass*", ".netrc*", ".npmrc*", ".pypirc*",
                "rclone.conf*", ".git-credentials*", ".htpasswd*", "users.json*", "*.sqlite*", "*.db", "*.db-*", "*.db.*",
                "*.dump", "*dump*.sql", "*.sql.gz", "*.bak*", "*.zip", "*.tar", "*.tar.*", "*.tgz", "*.7z")
SECRET_WORDS = ("secret", "token", "credential", "password", "passwd", "oauth", "api_key", "apikey")
SECRET_STEMS = {"secret", "secrets", "credential", "credentials", "token", "tokens", "password", "passwords", "passwd",
                "api_key", "api_keys", "apikeys", "local_settings"}
CODE_EXT = {".py", ".pyc", ".md", ".js", ".mjs", ".cjs", ".ts", ".css", ".html", ".sql", ".sh"}   # du code, pas une clé

# Contenu : une clé dans un fichier au nom ordinaire (réglages, notes, scripts). Les pages web et CSV sont exclus.
CONFIG_EXT = {"", ".yaml", ".yml", ".json", ".jsonl", ".toml", ".ini", ".cfg", ".conf", ".config", ".properties", ".txt",
              ".log", ".service", ".old", ".orig", ".save", ".xml"}
CONTENT_EXT = CONFIG_EXT | {".md", ".py", ".js", ".mjs", ".cjs", ".ts", ".sh", ".sql"}
CONTENT_MAX = 1_000_000
# (repère rapide, forme complète) : la forme n'est cherchée que si le repère est présent, pour rester rapide.
_STRONG = tuple((hint, re.compile(rx)) for hint, rx in (
    (b"PRIVATE KEY", rb"-----BEGIN [A-Z ]*PRIVATE KEY"), (b"AIza", rb"AIza[0-9A-Za-z_-]{35}"),
    (b"sk-", rb"sk-[A-Za-z0-9_-]{24,}"), (b"ghp_", rb"ghp_[A-Za-z0-9]{30,}"), (b"gho_", rb"gho_[A-Za-z0-9]{30,}"),
    (b"ghs_", rb"ghs_[A-Za-z0-9]{30,}"), (b"github_pat_", rb"github_pat_\w{30,}"), (b"GOCSPX-", rb"GOCSPX-[\w-]{20,}"),
    (b"1//0", rb"1//0[\w-]{30,}"), (b"ya29.", rb"ya29\.[\w-]{30,}"), (b"xox", rb"xox[abprs]-[\w-]{20,}"),
    (b"tskey-", rb"tskey-[\w-]{20,}"), (b"://", rb"://[^\s:/@'\"{}$<>]{1,80}:[^\s@/'\"{}$<>]{6,120}@")))
_WORD = rb"(?:secret|password|passwd|token|api_?key|private_?key|credential)[\w-]{0,20}['\"]?[ \t]*[:=][ \t]*"
_VALUE = rb"(?=[^\s'\"`]*\d)(?=[^\s'\"`]*[a-z])[a-z0-9_\-+=.][a-z0-9_\-+/=.]{15,}"
_ASSIGN = re.compile(_WORD + rb"['\"`]?" + _VALUE)               # réglages : valeur avec ou sans guillemets
_ASSIGN_QUOTED = re.compile(_WORD + rb"['\"`]" + _VALUE + rb"['\"`]")   # code et notes : valeur entre guillemets
_HINT_WORDS = (b"secret", b"passw", b"token", b"api_key", b"apikey", b"private_key", b"privatekey", b"credential")
_CONTENT_CACHE: dict[str, tuple[tuple, bool]] = {}              # fichier inchangé : pas relu

AGY_SETTINGS = {
    "enableTelemetry": False,
    "allowNonWorkspaceAccess": True,
    "permissions": {
        "allow": [],            # rempli avec les dossiers montés
        "deny": ["command(*)", "unsandboxed(*)", "write_file(*)", "mcp(*)", "execute_url(*)", "read_url(*)",
                 "read_file(/opt)", "read_file(/carbon)", "read_file(/proc)", "read_file(/sys)", "read_file(/run)"],
    },
}

# Dernier contrôle DANS l'enveloppe, avant de lancer l'agent : si systemd n'a pas appliqué un verrou, on refuse.
GUARD = r"""
refus() { echo "Enveloppe RO non conforme ($1) : chat refusé par sécurité." >&2; exit 97; }
[ "$(id -u)" != 0 ] || refus compte
for p in /etc/shadow /etc/fidia-horizon /root/.ssh /root/.gemini /run/docker.sock /run/systemd/private /run/dbus; do
  [ ! -e "$p" ] || refus "$p visible"
done
for d in / /srv /usr /opt "$@"; do
  [ "$d" != -- ] || break
  [ ! -w "$d" ] || refus "$d inscriptible"       # droit réel (montage compris), sans rien écrire
done
while IFS= read -r -d '' p; do                     # chaque secret doit paraître vide
  if [ -d "$p" ]; then [ -z "$(ls -A "$p" 2>/dev/null)" ] || refus "dossier privé lisible"
  elif [ -f "$p" ]; then [ ! -s "$p" ] || refus "secret lisible"; fi
done < /opt/masques || refus "liste des secrets"
if timeout 0.5 bash -c 'exec 3<>/dev/tcp/127.0.0.1/9144' 2>/dev/null; then refus "réseau local ouvert"; fi
while [ "$1" != -- ]; do shift; done; shift
H="$HOME/.gemini/antigravity-cli"
mkdir -p "$H" && cp /opt/token "$H/antigravity-oauth-token" && cp /opt/settings.json "$H/settings.json" || refus "dossier personnel"
exec "$@"
""".replace("9144", str(BRAIN_PORT)).replace("exit 97", f"exit {GUARD_EXIT}")


class SandboxError(RuntimeError):
    """L'enveloppe ne peut pas être garantie : on ne lance rien."""


# ---------------------------------------------------------------- inventaire et secrets
def readable_roots(paths) -> list[str]:
    """Dossiers montables : /srv/<x>… ou /home/<compte>/<x>…, sans élément caché. Tout le reste est écarté."""
    out = []
    for p in paths:
        real = os.path.realpath(str(p))
        parts = real.strip("/").split("/")
        deep = (parts[0] == "srv" and len(parts) >= 2) or (parts[0] == "home" and len(parts) >= 3)
        if deep and not any(x.startswith(".") for x in parts) and os.path.isdir(real) and real not in out:
            out.append(real)
    return out


def is_secret_name(name: str, extra=()) -> bool:
    low = name.lower()
    if any(fnmatch.fnmatchcase(low, pat) for pat in (*MASKED_FILES, *extra)):
        return True
    stem, ext = os.path.splitext(low)
    return stem in SECRET_STEMS or (ext not in CODE_EXT and any(w in low for w in SECRET_WORDS))


def has_secret(data: bytes, ext: str) -> bool:
    for hint, rx in _STRONG:
        if hint in data and any(m.start() == 0 or hint == b"://" or not data[m.start() - 1:m.start()].isalnum()
                                for m in rx.finditer(data)):      # « risk-… » n'est pas une clé « sk-… »
            return True
    low = data.lower()
    if not any(w in low for w in _HINT_WORDS):
        return False
    return (_ASSIGN if ext in CONFIG_EXT else _ASSIGN_QUOTED).search(low) is not None


def _content_secret(path: str) -> bool:
    """Contenu contrôlé une fois par version du fichier. Illisible ou disparu : masqué par prudence."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in CONTENT_EXT:
        return False
    try:
        st = os.stat(path)
        sig = (st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
        known = _CONTENT_CACHE.get(path)
        if known and known[0] == sig:
            return known[1]
        with open(path, "rb") as fh:                # au-delà de 1 Mo (données de marché), seul le début est contrôlé
            found = has_secret(fh.read(CONTENT_MAX), ext)
    except OSError:
        return True
    _CONTENT_CACHE[path] = (sig, found)
    return found


def secret_paths(roots, extra_dirs=(), extra_patterns=()) -> list[str]:
    """Chemins réels à masquer sous `roots`, d'après le nom puis le contenu. Les liens sont masqués par leur cible."""
    roots = [os.path.realpath(str(r)) for r in roots]
    extra = tuple(str(p).lower() for p in extra_patterns)
    out: set[str] = {os.path.realpath(str(d)) for d in extra_dirs if os.path.lexists(str(d))}

    def inside(p):
        return any(p == r or p.startswith(r + os.sep) for r in roots)

    def fail(exc):
        if not isinstance(exc, FileNotFoundError):       # dossier disparu pendant le parcours : rien à masquer
            raise SandboxError(f"inventaire illisible, secrets non vérifiables ({exc})") from exc

    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=fail):
            keep = []
            for d in dirnames:
                full = os.path.join(dirpath, d)
                if d.lower() in MASKED_DIRS or full in out or any(fnmatch.fnmatchcase(d.lower(), p) for p in MASKED_FILES):
                    out.add(os.path.realpath(full))
                else:
                    keep.append(d)
            dirnames[:] = keep
            for f in filenames:
                full = os.path.join(dirpath, f)
                if f == ".git" or is_secret_name(f, extra) or (not os.path.islink(full) and _content_secret(full)):
                    out.add(os.path.realpath(full))
    return sorted(p for p in out if inside(p))


class SecretWatch:
    """Surveille les secrets pendant un tour. Un masque suit le fichier, pas son nom : un secret remplacé ou créé
    après le lancement redeviendrait lisible. `alert()` rend un motif d'arrêt, ou None."""
    VOLATILE = ("*.sqlite*", "*.db", "*.db-*", "*.db.*")      # bases binaires, réécrites en permanence

    def __init__(self, roots, extra_dirs=(), extra_patterns=()):
        self.args = (readable_roots(roots), tuple(extra_dirs), tuple(extra_patterns))
        self.masked = secret_paths(*self.args)
        self.ids = {p: self._id(p) for p in self.masked}

    @staticmethod
    def _id(path):
        try:
            st = os.stat(path)
            return st.st_dev, st.st_ino
        except OSError:
            return None

    def _volatile(self, path) -> bool:
        return any(fnmatch.fnmatchcase(os.path.basename(path).lower(), p) for p in self.VOLATILE)

    def alert(self, full: bool = False) -> str | None:
        for p, before in self.ids.items():
            now = self._id(p)
            if now and now != before and not self._volatile(p):
                return "un fichier masqué a été remplacé"
        if full and any(p not in self.ids and not self._volatile(p) for p in secret_paths(*self.args)):
            return "un nouveau fichier sensible est apparu"
        return None


# ---------------------------------------------------------------- fichiers d'exécution
def _quote(path: str) -> str:
    """Chemin pour une propriété systemd (espaces, guillemets). Les caractères ambigus sont refusés."""
    if any(ord(c) < 32 for c in path):
        raise SandboxError("chemin avec caractère de contrôle dans l'inventaire")
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _bind(src, dest=None) -> str:
    if ":" in str(src):                    # séparateur source:destination de systemd
        raise SandboxError(f"chemin non pris en charge : {src}")
    return "BindReadOnlyPaths=" + _quote(str(src)) + (":" + _quote(dest) if dest else "")


def _runtime_file(name: str, text: str) -> Path:
    path = RUNTIME_DIR / name
    tmp = RUNTIME_DIR / f".{name}.{os.getpid()}.{os.urandom(4).hex()}"
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    return path


def _root_dir(name: str) -> Path:
    """Racine vide réutilisée : systemd n'y crée que des points de montage vides."""
    root = RUNTIME_DIR / name
    root.mkdir(parents=True, exist_ok=True)
    st = os.lstat(RUNTIME_DIR)
    if os.path.islink(RUNTIME_DIR) or os.path.islink(root) or st.st_uid != 0:
        raise SandboxError("dossier d'exécution du chat non sûr")
    os.chmod(RUNTIME_DIR, 0o755)
    os.chmod(root, 0o755)
    return root


def own_addresses() -> list[str]:
    """Adresses du serveur : sans elles, un service local resterait joignable par l'adresse publique."""
    try:
        r = subprocess.run(["ip", "-j", "addr"], capture_output=True, text=True, timeout=5, check=True)
        addrs = [a["local"] for i in json.loads(r.stdout) for a in i.get("addr_info", []) if a.get("local")]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        raise SandboxError("adresses du serveur illisibles : isolement réseau non garanti") from exc
    if not addrs:
        raise SandboxError("aucune adresse trouvée : isolement réseau non garanti")
    return addrs


def public_resolvers(text: str) -> list[str]:
    """Serveurs DNS publics seulement (celui du serveur, 127.0.0.53, est bloqué comme tout le réseau local)."""
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "nameserver":
            try:
                if ipaddress.ip_address(parts[1]).is_global:
                    out.append(parts[1])
            except ValueError:
                continue
    return out[:3] or ["1.1.1.1", "8.8.4.4"]


def _common(root: Path, memory_max: str, timeout: int, tasks: int) -> list[str]:
    return [
        f"RootDirectory={root}", "MountAPIVFS=yes", "ProtectSystem=strict", "PrivateTmp=yes", "PrivateDevices=yes",
        "PrivateIPC=yes", "InaccessiblePaths=-+/dev/shm", "DynamicUser=yes", "NoNewPrivileges=yes", "UMask=0077",
        "ProtectProc=invisible", "ProcSubset=pid", "ProtectKernelTunables=yes", "ProtectKernelModules=yes",
        "ProtectKernelLogs=yes", "ProtectControlGroups=yes", "ProtectClock=yes", "ProtectHostname=yes",
        "RestrictNamespaces=yes", "RestrictSUIDSGID=yes", "RestrictRealtime=yes", "LockPersonality=yes",
        "SystemCallArchitectures=native", "SystemCallErrorNumber=EPERM",
        "SystemCallFilter=~@mount @privileged @raw-io @reboot @swap @module @debug open_by_handle_at name_to_handle_at",
        "BindReadOnlyPaths=/usr", "BindReadOnlyPaths=/usr/bin:/bin", "BindReadOnlyPaths=/usr/lib:/lib",
        "BindReadOnlyPaths=/usr/lib64:/lib64", "BindReadOnlyPaths=-/etc/ld.so.cache", "BindReadOnlyPaths=-/etc/alternatives",
        f"MemoryMax={memory_max}", "MemorySwapMax=0", f"TasksMax={tasks}", f"RuntimeMaxSec={int(timeout)}",
        "TimeoutStopSec=5", "Nice=10",
    ]


def _argv(unit: str, props: list[str], env: dict, cmd: list[str]) -> list[str]:
    argv = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect", "--expand-environment=no", f"--unit={unit}"]
    for p in props:
        argv += ["-p", p]
    for k, v in env.items():
        argv += ["-E", f"{k}={v}"]
    return argv + ["--", *cmd]


# ---------------------------------------------------------------- les deux enveloppes
def jail_argv(cmd: list[str], roots, unit: str, upload_dir=None, masked=None, binary=None, token=None,
              memory_max="1500M", timeout=300) -> list[str]:
    """Commande `cmd` dans l'enveloppe du chat. `binary` est monté en /opt/agy ; `token` en /opt/token."""
    roots = readable_roots(roots)
    if not roots:
        raise SandboxError("aucun dossier de l'inventaire à montrer")
    root = _root_dir("racine")
    resolv = _runtime_file("resolv.conf", "".join(
        f"nameserver {ip}\n" for ip in public_resolvers(
            UPSTREAM_RESOLV.read_text(encoding="utf-8") if UPSTREAM_RESOLV.is_file() else "")))
    visible = roots + ([UPLOAD_MOUNT] if upload_dir else [])
    settings = json.loads(json.dumps(AGY_SETTINGS))
    settings["permissions"]["allow"] = [f"read_file({p})" for p in visible]
    settings_file = _runtime_file(f"settings-{unit}.json", json.dumps(settings))
    props = _common(root, memory_max, timeout, 256) + [
        "AmbientCapabilities=CAP_DAC_READ_SEARCH", "CapabilityBoundingSet=CAP_DAC_READ_SEARCH",
        "RestrictAddressFamilies=AF_INET AF_INET6 AF_NETLINK",      # pas d'AF_UNIX : aucune socket locale
        "IPAddressDeny=" + " ".join([*DENIED_NETS, *own_addresses()]),
        "TemporaryFileSystem=/carbon:rw,mode=0777,size=256M", "WorkingDirectory=/carbon",
        "BindReadOnlyPaths=/etc/ssl", "BindReadOnlyPaths=-/etc/nsswitch.conf",
        _bind(resolv, "/etc/resolv.conf"), _bind(settings_file, "/opt/settings.json"),
    ]
    if binary:
        props.append(_bind(os.path.realpath(binary), "/opt/agy"))
    if token:
        props.append(_bind(token, "/opt/token"))
    masked = secret_paths(roots) if masked is None else masked
    masked_file = _runtime_file(f"masques-{unit}", "".join(f"{p}\0" for p in masked))
    props.append(_bind(masked_file, "/opt/masques"))
    props += [_bind(r) for r in roots]
    if upload_dir:
        props.append(_bind(upload_dir, UPLOAD_MOUNT))
    props += ["InaccessiblePaths=" + _quote("-+" + p) for p in masked]   # « + » : chemin vu dans la racine de l'enveloppe
    env = {"HOME": "/carbon/home", "LANG": "C.UTF-8", "TERM": "dumb", "PATH": "/usr/bin:/bin"}
    return _argv(unit, props, env, cmd)


def carbon_argv(binary: str, agy_args: list[str], roots, unit: str, upload_dir=None, masked=None,
                memory_max="1500M", timeout=300, token: Path | None = None) -> list[str]:
    token = token or TOKEN_FILE
    if not token.is_file():
        raise SandboxError("Connexion Gemini absente (jeton introuvable).")
    roots = readable_roots(roots)
    cmd = ["/bin/bash", "-c", GUARD, "carbon", *roots, "--", "/opt/agy", *agy_args]
    return jail_argv(cmd, roots, unit, upload_dir, masked, binary, token, memory_max, timeout)


def cleanup(unit: str | None) -> None:
    if unit:
        (RUNTIME_DIR / f"settings-{unit}.json").unlink(missing_ok=True)
        (RUNTIME_DIR / f"masques-{unit}").unlink(missing_ok=True)


def pdf_argv(unit: str, pages: int, max_bytes: int, timeout: int) -> list[str]:
    """Lecture d'un PDF sans réseau, sans privilège, 256 Mo au plus. Le PDF arrive par l'entrée standard :
    ni son nom ni aucun fichier du serveur n'est visible."""
    script = ('cat > /travail/f.pdf || exit 1; cd /travail; '
              'pdfinfo f.pdf 2>/dev/null | grep -a "^Pages:" | head -n 1; echo "--texte--"; '
              'set -o pipefail; pdftotext -q -layout -l "$1" f.pdf - | head -c "$2"; '
              's=${PIPESTATUS[0]}; [ "$s" = 141 ] && s=0; exit "$s"')
    props = _common(_root_dir("racine-pdf"), "256M", timeout, 16) + [
        "CapabilityBoundingSet=", "PrivateNetwork=yes", "RestrictAddressFamilies=~AF_UNIX AF_INET AF_INET6 AF_NETLINK AF_PACKET", "WorkingDirectory=/",
        "TemporaryFileSystem=/travail:rw,mode=0777,size=64M"]
    return _argv(unit, props, {"LANG": "C.UTF-8", "PATH": "/usr/bin:/bin"},
                 ["/bin/bash", "-c", script, "pdf", str(pages), str(max_bytes)])
