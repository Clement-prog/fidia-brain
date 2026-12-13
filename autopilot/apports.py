"""Apports de documents et d'idées dans un projet (brain-clarity-1.0, 12/12/2026).

Deux temps, toujours dans cet ordre :
  1. ANALYSE (aucune écriture dans le projet) : contrôle déterministe (même empreinte qu'un apport déjà
     enregistré, passages proches dans les documents du projet), puis avis d'un moteur d'IA SANS outils,
     à qui l'on donne le texte des documents : verdict, ce qui existe déjà, suite proposée.
  2. INTÉGRATION (sur clic) : document enregistré dans docs/apports/ du projet, ligne ajoutée au journal de
     STATE.md, mission créée pour le Robot Ouvrier, commit sur la branche du projet. Interdit sur un
     dépôt protégé, refusé si le robot travaille sur le projet ou si le dossier contient du travail non validé.

Les analyses sont conservées dans var/brain.sqlite (table apports).
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import unicodedata
from datetime import datetime
from pathlib import Path

from . import scope_guard
from .config import TZ, Config
from .registry import Registry, is_within
from .runner import check_isolation
from .taskqueue import Queue

ALLOWED_EXT = {".md", ".txt", ".csv", ".json"}
MAX_BYTES = 1024 * 1024
CONTEXT_FILES = ("PROJECT.md", "STATE.md", "REFERENTIEL_PEDAGOGIQUE.md")
APPORTS_DIR = "docs/apports"
DOC_CHARS = 20000
PROMPT_DOC_CHARS = 8000
MAX_APPORT_FILES = 40
VERDICTS = {"nouveau": "Nouveau & utile", "complementaire": "Complémentaire", "redondant": "Déjà couvert (redondant)"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS apports(
  id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL, title TEXT NOT NULL, filename TEXT,
  text TEXT NOT NULL, sha TEXT NOT NULL, status TEXT NOT NULL, engine TEXT, analysis TEXT,
  path TEXT, task_id INTEGER, commit_sha TEXT, error TEXT, created_at REAL, updated_at REAL
);
CREATE INDEX IF NOT EXISTS apports_p ON apports(project_id, id);
"""


class ApportError(ValueError):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.code = code


# ------------------------------------------------------------------ texte
def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def sha(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


def _plain(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    return "".join(c for c in s if not unicodedata.combining(c))


STOP = set("avec dans pour plus mais tout tous toute toutes cette celle celui ceux sans sous entre leur leurs nous vous "
           "elle elles dont alors aussi comme etre avoir fait faire faut sont etait sera chaque projet plus moins tres "
           "that this with from have will what when your".split())


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{4,}", _plain(text)) if w not in STOP}


def validate(title: str, text: str, filename: str | None) -> tuple[str, str, str | None]:
    title = normalize(title)[:120]
    text = str(text or "")
    if filename:
        filename = Path(str(filename)).name[:120]
        ext = Path(filename).suffix.lower()
        if ext not in ALLOWED_EXT:
            raise ApportError(f"type de fichier refusé ({ext or 'sans extension'}) : .md, .txt, .csv ou .json seulement")
    if not normalize(text):
        raise ApportError("le document ou la note est vide")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ApportError("document trop volumineux (1 Mio au maximum)")
    if not title:
        title = (Path(filename).stem if filename else normalize(text)[:60]) or "Apport"
    return title, text, filename


# ------------------------------------------------------------------ documents existants
def existing_docs(pdir: Path | None) -> list[tuple[str, str]]:
    if not pdir:
        return []
    out = []
    for name in CONTEXT_FILES:
        p = pdir / name
        if p.is_file():
            out.append((name, p.read_text(encoding="utf-8", errors="replace")[:DOC_CHARS]))
    d = pdir / APPORTS_DIR
    if d.is_dir():
        for p in sorted(d.glob("*.md"))[-MAX_APPORT_FILES:]:
            out.append((f"{APPORTS_DIR}/{p.name}", p.read_text(encoding="utf-8", errors="replace")[:DOC_CHARS]))
    return out


def sections(rel: str, text: str) -> list[tuple[str, str, str]]:
    out, head, buf = [], "(début du fichier)", []
    for line in text.splitlines():
        if re.match(r"^#{1,4}\s", line):
            if "".join(buf).strip():
                out.append((rel, head, "\n".join(buf)))
            head, buf = line.lstrip("#").strip()[:100], []
        else:
            buf.append(line)
    if "".join(buf).strip():
        out.append((rel, head, "\n".join(buf)))
    return out


def similar(text: str, docs: list[tuple[str, str]], top: int = 5) -> list[dict]:
    """Passages des documents du projet qui recoupent l'apport (part des mots de l'apport qu'on y retrouve)."""
    a = words(text)
    if not a:
        return []
    found = []
    for rel, body in docs:
        for f, head, sec in sections(rel, body):
            s = words(sec)
            if not s:
                continue
            common = a & s
            cover = len(common) / len(a)
            if cover >= 0.15 and len(common) >= 3:
                found.append({"fichier": f, "section": head, "recouvrement": round(cover, 2),
                              "extrait": normalize(sec)[:240]})
    found.sort(key=lambda x: -x["recouvrement"])
    return found[:top]


def duplicate_of(text: str, docs: list[tuple[str, str]]) -> str | None:
    h = sha(text)
    for rel, body in docs:
        if f"empreinte : {h}" in body or normalize(body).endswith(normalize(text)) and len(normalize(text)) > 40:
            return rel
    return None


# ------------------------------------------------------------------ avis du moteur
def prompt(space: dict, title: str, text: str, docs: list[tuple[str, str]], matches: list[dict]) -> str:
    if docs:
        corpus = "\n\n".join(f"=== {rel} ===\n{body[:PROMPT_DOC_CHARS]}" for rel, body in docs)
    else:
        corpus = "(aucun document : espace de réflexion libre, pas encore de projet)"
    pre = "\n".join(f"- {m['fichier']} § {m['section']} (recouvrement {int(m['recouvrement'] * 100)} %)"
                    for m in matches) or "- aucun recouvrement net détecté"
    return f"""Tu es l'analyste de Fidia Brain. Clément propose d'ajouter un document ou une idée à l'espace « {space['title']} ».
Tu n'as aucun outil : tout ce qu'il faut est ci-dessous. Tu ne modifies rien, tu rends seulement un avis.

Compare l'APPORT aux DOCUMENTS EXISTANTS et réponds UNIQUEMENT par un objet JSON valide, sans texte autour :
{{
  "verdict": "nouveau" | "complementaire" | "redondant",
  "resume": "une phrase claire : ce que l'apport contient",
  "existant": [{{"fichier": "...", "section": "...", "extrait": "citation courte et exacte"}}],
  "plan": "si l'apport est utile : où et comment l'intégrer exactement (fichiers, sections, étapes), en français simple",
  "mission": "si utile : consigne courte pour le robot qui réalisera l'intégration, sinon chaîne vide",
  "angles": ["si redondant : 2 ou 3 angles alternatifs vraiment différents, sinon liste vide"]
}}
Règles : « nouveau » = sujet absent des documents ; « complementaire » = sujet présent mais l'apport ajoute des
éléments précis ; « redondant » = déjà traité pour l'essentiel. Cite seulement des passages réellement présents.

=== PRÉ-CONTRÔLE AUTOMATIQUE (passages proches) ===
{pre}

=== DOCUMENTS EXISTANTS ===
{corpus}

=== APPORT : {title} ===
{text[:60000]}
"""


def parse_analysis(raw: str, matches: list[dict], dup: str | None) -> dict:
    data = None
    for m in re.finditer(r"\{", raw or ""):
        depth = 0
        for j in range(m.start(), len(raw)):
            depth += {"{": 1, "}": -1}.get(raw[j], 0)
            if depth == 0:
                try:
                    cand = json.loads(raw[m.start():j + 1])
                except ValueError:
                    cand = None
                if isinstance(cand, dict) and "verdict" in cand:
                    data = cand
                break
        if data:
            break
    fallback = data is None
    data = data or {}
    v = _plain(str(data.get("verdict") or ""))
    verdict = "redondant" if "redond" in v or "couvert" in v else "complementaire" if "compl" in v else \
        "nouveau" if "nouv" in v else None
    if dup:
        verdict = "redondant"
    if not verdict:
        top = matches[0]["recouvrement"] if matches else 0
        verdict = "redondant" if top >= 0.8 else "complementaire" if top >= 0.35 else "nouveau"
    existant = [e for e in (data.get("existant") or []) if isinstance(e, dict)][:6]
    if dup:
        existant.insert(0, {"fichier": dup, "section": "document identique", "extrait": "même contenu déjà enregistré"})
    if not existant:
        existant = [{k: m[k] for k in ("fichier", "section", "extrait")} for m in matches[:3]]
    angles = [str(a) for a in (data.get("angles") or []) if str(a).strip()][:3]
    return {"verdict": verdict, "verdict_fr": VERDICTS[verdict], "resume": str(data.get("resume") or "")[:600],
            "existant": existant, "plan": str(data.get("plan") or "")[:4000],
            "mission": str(data.get("mission") or "")[:2000], "angles": angles,
            "precontrole": matches, "doublon": dup,
            "avis_brut": (raw or "")[-3000:] if fallback else None}


# ------------------------------------------------------------------ mémoire des apports
class Store:
    def __init__(self, db_path):
        self.db_path = Path(db_path)
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self):
        c = sqlite3.connect(self.db_path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        return c

    def add(self, project_id, title, filename, text, engine) -> int:
        now = time.time()
        with self._conn() as c:
            return c.execute("INSERT INTO apports(project_id,title,filename,text,sha,status,engine,created_at,updated_at)"
                             " VALUES(?,?,?,?,?,?,?,?,?)", (project_id, title, filename, text, sha(text),
                                                            "analyse_en_cours", engine, now, now)).lastrowid

    def update(self, aid, **kw) -> None:
        kw["updated_at"] = time.time()
        cols = ",".join(f"{k}=?" for k in kw)
        with self._conn() as c:
            c.execute(f"UPDATE apports SET {cols} WHERE id=?", (*kw.values(), aid))

    def get(self, project_id, aid) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM apports WHERE id=? AND project_id=?", (aid, project_id)).fetchone()
        return self._row(r) if r else None

    def list(self, project_id, limit=20) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM apports WHERE project_id=? ORDER BY id DESC LIMIT ?",
                             (project_id, limit)).fetchall()
        out = []
        for r in rows:
            d = self._row(r)
            d["text_excerpt"] = normalize(d.pop("text"))[:300]
            out.append(d)
        return out

    @staticmethod
    def _row(r) -> dict:
        d = dict(r)
        d["analysis"] = json.loads(d["analysis"]) if d.get("analysis") else None
        d["created_txt"] = datetime.fromtimestamp(d["created_at"] or 0, TZ).strftime("%d/%m %H:%M")
        return d


def analyse(store: Store, aid: int, space: dict, run_engine) -> dict:
    """Analyse (aucune écriture dans le projet). `run_engine(prompt) -> texte`."""
    row = store.get(space["id"], aid)
    pdir = Path(space["path"]) if space.get("kind") in ("project", "protected") else None
    docs = existing_docs(pdir)
    matches = similar(row["text"], docs)
    dup = duplicate_of(row["text"], docs)
    try:
        raw = "" if dup else run_engine(prompt(space, row["title"], row["text"], docs, matches))
        res = parse_analysis(raw, matches, dup)
        store.update(aid, status="analyse", analysis=json.dumps(res, ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001
        res = parse_analysis("", matches, dup)
        res["erreur_moteur"] = f"{type(exc).__name__}: {exc}"[:400]
        store.update(aid, status="analyse", analysis=json.dumps(res, ensure_ascii=False), error=res["erreur_moteur"])
    return res


# ------------------------------------------------------------------ intégration dans le projet
def slug(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", _plain(title)).strip("-")
    return (s or "apport")[:50]


def document_body(title, text, filename, analysis, h, when) -> str:
    fence = Path(filename or "").suffix.lower() in (".csv", ".json")
    a = analysis or {}
    lines = [f"# {title}", "",
             f"- ajouté le : {when:%d/%m/%Y %H:%M} (Paris), depuis l'Atelier de la console Fidia Brain",
             f"- fichier d'origine : {filename or '(texte collé)'}",
             f"- empreinte : {h}",
             f"- avis de l'analyse : {a.get('verdict_fr', '—')}", ""]
    if a.get("resume"):
        lines += [f"> {a['resume']}", ""]
    if a.get("plan"):
        lines += ["## Plan d'intégration proposé", "", a["plan"], ""]
    lines += ["## Contenu", ""]
    lines += [f"```{Path(filename).suffix.lstrip('.')}", text.rstrip(), "```"] if fence else [text.rstrip()]
    return "\n".join(lines) + "\n"


def append_journal(state_text: str, line: str) -> str:
    """Ajoute une ligne à la fin de la section « Journal » de STATE.md (ou à la fin du fichier)."""
    lines = state_text.splitlines()
    start = next((i for i, l in enumerate(lines) if re.match(r"^##\s.*journal", _plain(l))), None)
    if start is None:
        return state_text.rstrip("\n") + "\n\n" + line + "\n"
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    insert = end
    while insert > start + 1 and not lines[insert - 1].strip():
        insert -= 1
    lines.insert(insert, line)
    return "\n".join(lines) + "\n"


def integrate(cfg: Config, project_id: str, aid: int, store: Store | None = None, clock=time.time) -> dict:
    reg = Registry(cfg.registry_path)
    store = store or Store(cfg.db_path)
    row = store.get(project_id, aid)
    if not row:
        raise ApportError(f"apport #{aid} introuvable dans « {project_id} »", 404)
    if row["status"] == "integre":
        raise ApportError(f"apport #{aid} déjà intégré ({row['path']})", 409)
    if row["status"] != "analyse":
        raise ApportError("analyse pas encore terminée", 409)
    project = reg.get(project_id)
    q = Queue(cfg.db_path)
    if q.list(project_id, "running"):
        raise ApportError("le Robot Ouvrier travaille sur ce projet : réessayez à la fin de sa mission", 409)
    try:
        pdir, allowed = check_isolation(project, reg.protected_paths())
    except Exception as exc:  # noqa: BLE001
        raise ApportError(f"isolement du projet non garanti : {exc}", 409)
    when = datetime.fromtimestamp(clock(), TZ)
    target = pdir / APPORTS_DIR / f"{when:%Y-%m-%d}-{slug(row['title'])}.md"
    n = 2
    while target.exists():
        target = target.with_name(f"{when:%Y-%m-%d}-{slug(row['title'])}-{n}.md")
        n += 1
    state = pdir / "STATE.md"
    for p in (target, state):
        if not any(is_within(p, a) for a in allowed):
            raise ApportError(f"{p} est hors du périmètre d'écriture du projet", 403)
    dirty = scope_guard.porcelain(pdir)
    if dirty:
        raise ApportError("le dossier du projet contient du travail non validé (" + ", ".join(sorted(dirty)[:5])
                          + ") : laissez le robot terminer ou validez ce travail d'abord", 409)
    analysis = row["analysis"] or {}
    rel = str(target.relative_to(pdir))
    old_state = state.read_text(encoding="utf-8") if state.exists() else None
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(document_body(row["title"], row["text"], row["filename"], analysis, row["sha"], when),
                      encoding="utf-8")
    tid = None
    try:
        if analysis.get("verdict") != "redondant" and (analysis.get("mission") or analysis.get("plan")):
            consigne = (f"Intégrer l'apport « {row['title']} » enregistré dans {rel}.\n\n"
                        + (analysis.get("mission") or "") + "\n\nPlan proposé par l'analyse :\n"
                        + (analysis.get("plan") or "(voir le document)"))
            tid = q.add(project_id, f"Intégrer l'apport « {row['title'][:80]} »", consigne)
        line = (f"- {when:%d/%m/%Y %H:%M} [Fidia Brain — Atelier] Apport ajouté : `{rel}` "
                f"(avis : {analysis.get('verdict_fr', '—')})" + (f" ; mission #{tid} créée pour le Robot Ouvrier." if tid else "."))
        state.write_text(append_journal(old_state or "# STATE\n\n## Journal\n", line), encoding="utf-8")
        g = scope_guard.git
        g(pdir, "add", "--", rel, "STATE.md")
        g(pdir, "-c", "user.name=Fidia Brain", "-c", "user.email=brain@srv2021161.local",
          "commit", "-q", "-m", f"brain: apport « {row['title'][:60]} » ({rel})")
        commit = scope_guard.head(pdir)
    except Exception as exc:  # noqa: BLE001 — retour à l'état antérieur, rien de partiel
        scope_guard.git(pdir, "reset", "-q", "--", rel, "STATE.md", check=False)
        if target.exists():
            target.unlink()
        if old_state is not None:
            state.write_text(old_state, encoding="utf-8")
        if tid:
            q.set_status(tid, "cancelled")
        raise ApportError(f"intégration annulée : {exc}", 500)
    store.update(aid, status="integre", path=rel, task_id=tid, commit_sha=commit)
    q.event("apport", f"apport #{aid} intégré : {rel}" + (f" (mission #{tid})" if tid else ""), project_id, tid)
    return {"path": rel, "task_id": tid, "commit": commit}
