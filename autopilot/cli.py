"""Commande `./brain` — interface en français de l'autopilote Fidia Brain."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time


from . import compete as compete_mod
from . import engines as engines_mod
from . import metrics as metrics_mod
from . import models as models_mod
from . import sandbox
from .config import RUNNER_UNIT, WORKER_UNIT_PREFIX, Config
from .create_project import create_project
from .registry import Registry, RegistryError
from .runner import Runner, RunnerBusy, fmt_ts, runner_pid, sacred_window
from .taskqueue import Queue

STATUS_FR = {"pending": "en attente", "running": "en cours", "done": "terminée et vérifiée", "blocked": "BLOQUÉE",
             "cancelled": "annulée", "review": "match à départager"}


def _cfg() -> Config:
    cfg = Config.from_env()
    cfg.ensure()
    return cfg


def cmd_create_project(a):
    cfg = _cfg()
    info = create_project(cfg, a.project_id, title=a.titre, goal=a.objectif, verify_cmd=a.verify_cmd,
                          engines=a.moteurs.split(",") if a.moteurs else None, tasks=a.tache or None,
                          allowed_paths=a.allowed or None, app_url=a.app_url, app_label=a.app_label)
    print(f"✅ Projet « {info['id']} » créé.")
    print(f"   Dossier      : {info['path']}")
    print(f"   Branche Git  : {info['branch']}")
    print(f"   Périmètre    : {', '.join(info['allowed_paths'])}")
    print(f"   Vérification : {info['verify_cmd']}")
    print(f"   Moteurs      : {' → '.join(info['engines'])}")
    print(f"   Missions     : {', '.join('#' + str(t) for t in info['task_ids'])}")
    if info.get("app_url"):
        print(f"   Interface    : {info['app_url']}")
    if info.get("github_repo"):
        print(f"   GitHub       : {info['github_repo']} (si le dépôt n'existe pas encore : voir STATE.md du projet)")
    print(f"\nÉtape suivante : complétez l'objectif dans {info['path']}/PROJECT.md, puis lancez « ./brain start ».")


def cmd_import_zip(a):
    """📦 Import sécurisé d'une archive .zip : contrôle, décompression dans var/imports/, inventaire, comparaison."""
    from . import zip_import as zi
    from pathlib import Path
    cfg = _cfg()
    if sacred_window(time.time())[0]:
        print("🌙 Créneau réservé 23:25–01:20 (Paris) : import après 01:20.", file=sys.stderr)
        return 3
    reg = Registry(cfg.registry_path)
    project = reg.get(a.project_id)          # RegistryError si inconnu
    from .registry import is_within
    from .runner import effective_protected
    for prot in effective_protected(project, reg.protected_paths()):
        if is_within(project["path"], prot):
            print("❌ Projet protégé : import refusé.", file=sys.stderr)
            return 2
    zpath = Path(a.fichier)
    if not zpath.is_file():
        print(f"❌ Fichier introuvable : {zpath}", file=sys.stderr)
        return 2
    try:
        row = zi.import_archive(cfg, a.project_id, Path(project["path"]), zpath, zpath.name)
    except zi.ZipImportError as exc:
        print(f"❌ Archive refusée : {exc}", file=sys.stderr)
        return 2
    inv, cmp = row["inventory"], row["comparison"]
    c = cmp["compteurs"]
    print(f"✅ Archive « {row['name']} » importée (import #{row['id']}).")
    print(f"   Dossier      : {row['dir']}/contenu  (hors de tout dépôt Git ; rien n'est exécuté)")
    print(f"   Fichiers     : {inv['nb_fichiers']} · {inv['taille_totale']:,} octets".replace(",", " "))
    print(f"   Types        : {', '.join(inv['types'])}")
    print(f"   Comparaison  : {c['identique']} identiques · {c['modifie']} modifiés · {c['nouveau']} nouveaux · "
          f"{c['absent']} absents de l'archive")
    for r in [r for r in cmp["fichiers"] if r["statut"] != "identique"][:a.n]:
        print(f"     [{zi.STATUSES_FR[r['statut']]:<9}] {r['chemin']}")
    store = zi.Store(cfg.db_path)
    if a.sans_ia:
        res = zi.analyse(store, a.project_id, row["id"], {"title": project.get("title") or a.project_id}, None)
    else:
        from . import webconsole as wc
        print(f"   Avis de l'IA ({a.moteur}, sans outils)…")
        res = wc.zip_analyse(a.project_id, row["id"], a.moteur)
    print(f"\n💡 Avis ({res.get('source', '')}) : {res.get('avis')}")
    for r in res.get("risques") or []:
        print(f"   ⚠️ {r}")
    if a.mission:
        m = zi.create_mission(cfg, a.project_id, row["id"], store)
        print(f"📋 Mission #{m['task_id']} créée : {m['title']} ({m['duration_est']})")
    if a.nouveau_projet:
        n = zi.new_project_from_import(cfg, a.project_id, row["id"], a.nouveau_projet, store=store)
        print(f"🚀 Projet « {n['project_id']} » créé : {n['path']} (commit « import initial » {n['commit'][:8]})")
    return 0


def cmd_essai(a):
    """🧪 Essai de modèle : copie locale Git isolée, branche essai/<modele>/<sujet>, rapport + .patch."""
    from . import model_trial as mt
    cfg = _cfg()
    t = mt.Trial(cfg, a.project_id, a.moteur, a.consigne, subject=a.sujet, model=a.modele, timeout_s=a.delai,
                 baseline=not a.sans_tests_avant, log=print)
    try:
        rec = t.prepare()
    except mt.TrialError as exc:
        print(f"❌ Essai refusé : {exc}", file=sys.stderr)
        return 3 if exc.code == 409 else 2
    print(f"🧪 Essai « {rec['name']} » — {rec['engine']} · {rec['model']}")
    print(f"   Copie locale : {rec['clone_dir']}  (branche {rec['branch']}, le projet d'origine n'est jamais modifié)")
    rec = t.execute()
    print(f"\n{mt.STATUS_FR.get(rec['status'], rec['status'])}")
    for label, key in (("Tests avant", "tests_before"), ("Tests après", "tests_after")):
        v = rec.get(key)
        if v:
            print(f"   {label:<12}: {'✅' if v['ok'] else '❌'} {v.get('summary') or 'code ' + str(v['code'])}")
    print(f"   Fichiers    : {len(rec['files'])} (+{rec['insertions']} / −{rec['deletions']} lignes)")
    for f in rec["files"][:a.n]:
        print(f"     [{f['status']:<9}] {f['path']}")
    for n in rec["notes"]:
        print(f"   ⚠️ {n}")
    print(f"   Rapport     : {rec['report_dir']}/RAPPORT.md")
    if rec.get("patch"):
        print(f"   .patch      : {rec['patch']}  → relire, puis « git apply --check » et « git am » dans {rec['project_dir']}")
    return 0 if rec["status"] in ("reussi", "aucune_modification") else 1


def cmd_essais(a):
    from . import model_trial as mt
    cfg = _cfg()
    projects = [a.project_id] if a.project_id else [p["id"] for p in Registry(cfg.registry_path).projects()]
    found = False
    for pid in projects:
        for r in mt.list_trials(cfg, pid):
            found = True
            print(f"{r['name']:<58} {r['status_txt']:<38} {r['branch']}"
                  + ("" if r["clone_present"] else "  (copie supprimée)"))
    if not found:
        print(f"Aucun essai de modèle (racine : {cfg.trials_root}).")


def cmd_essai_nettoyer(a):
    from . import model_trial as mt
    try:
        r = mt.remove_clone(_cfg(), a.project_id, a.nom)
    except mt.TrialError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 2
    print("🧹 Copie locale supprimée (rapport et .patch conservés)." if r["removed"] else "Copie déjà absente.")
    return 0


def cmd_projects(a):
    cfg = _cfg()
    reg = Registry(cfg.registry_path)
    q = Queue(cfg.db_path)
    projects = reg.projects()
    if not projects:
        print("Aucun projet. Créez-en un : ./brain create-project mon-projet --titre \"Mon projet\"")
    for p in projects:
        c = q.counts(p["id"])
        print(f"• {p['id']:<24} {p.get('status', 'active'):<8} {p['path']}  "
              f"[{c.get('pending', 0)} en attente · {c.get('done', 0)} validées · {c.get('blocked', 0)} bloquées]")
    print("\nZones protégées (jamais modifiées) :")
    for path in reg.protected_paths():
        print(f"  🔒 {path}")


def cmd_add_task(a):
    cfg = _cfg()
    Registry(cfg.registry_path).get(a.project_id)
    prompt = a.description or a.titre
    from .estimate import LONG_TRANCHES, normalize_tranche, rule_estimate
    auto = rule_estimate(f"{a.titre}\n{prompt}")
    tranche = normalize_tranche(getattr(a, "duree", None)) or auto["tranche"]
    longue = bool(getattr(a, "tache_longue", False))
    if longue and tranche not in LONG_TRANCHES:
        tranche = "30 min"
    tid = Queue(cfg.db_path).add(a.project_id, a.titre, prompt, priority=a.priorite, verify_cmd=a.verify_cmd,
                                 duration_est=tranche, duration_why=auto["justification"], long_task=longue)
    print(f"✅ Mission #{tid} ajoutée au projet « {a.project_id} » (le Robot Ouvrier la réalisera).")
    print(f"   ⏱️ Durée estimée : {tranche} — {auto['justification']}"
          + ("\n   ⏳ Tâche longue : délai étendu, toujours arrêté avant 23:25." if longue else ""))


def cmd_tasks(a):
    cfg = _cfg()
    tasks = Queue(cfg.db_path).list(a.project_id, a.statut)
    if not tasks:
        print("Aucune mission.")
    for t in tasks:
        print(f"#{t.id:<4} {t.project_id:<20} {STATUS_FR.get(t.status, t.status):<11} essais {t.attempts}  {t.title}")
        if a.details and t.last_error:
            print("      dernier motif : " + t.last_error.strip().splitlines()[0][:160])


def cmd_retry(a):
    q = Queue(_cfg().db_path)
    q.reset_attempts(a.task_id)
    print(f"✅ Mission #{a.task_id} remise dans la file (compteur d'essais remis à zéro).")


def cmd_cancel(a):
    Queue(_cfg().db_path).set_status(a.task_id, "cancelled")
    print(f"✅ Mission #{a.task_id} annulée.")


def cmd_run(a):
    cfg = _cfg()
    try:
        r = Runner(cfg, project=a.projet, until_empty=a.jusqu_a_vide, log=print, max_cycles=a.cycles)
        r.run()
    except RunnerBusy as exc:
        print(f"⚠️  {exc}. Voir « ./brain status ».")
        return 1


def _unit_active(unit) -> bool:
    return subprocess.run(["systemctl", "is-active", "--quiet", unit]).returncode == 0


def cmd_start(a):
    cfg = _cfg()
    if runner_pid(cfg.lock_path) or _unit_active(RUNNER_UNIT):
        print("ℹ️  Le Robot Ouvrier travaille déjà. Suivi : ./brain status")
        return 0
    brain = str(cfg.home / "brain")
    cmd = ["systemd-run", f"--unit={RUNNER_UNIT}", "--collect", "--quiet",
           "-p", f"WorkingDirectory={cfg.home}", "-E", "LANG=C.UTF-8",
           "-E", f"BRAIN_HOME={cfg.home}", "-E", f"BRAIN_PROJECTS_ROOT={cfg.projects_root}",
           "-E", f"BRAIN_REGISTRY={cfg.registry_path}", "-E", f"BRAIN_VAR={cfg.var_dir}",
           brain, "run"] + (["--projet", a.projet] if a.projet else [])
    with_stop = cfg.stop_path
    if with_stop.exists():
        with_stop.unlink()
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("❌ Démarrage impossible : " + (r.stderr or r.stdout))
        return 1
    time.sleep(2)
    print("✅ Robot Ouvrier lancé en arrière-plan (il continue même si vous fermez le terminal ou la page).")
    print("   Suivi : ./brain status    ·    Journal : ./brain logs    ·    Arrêt : ./brain stop")


def cmd_stop(a):
    cfg = _cfg()
    cfg.stop_path.write_text(time.strftime("%Y-%m-%d %H:%M:%S"))
    if not a.maintenant:
        print("✅ Arrêt demandé : le Robot Ouvrier termine sa mission en cours puis s'arrête proprement.")
        print("   (Pour couper immédiatement, sans attendre : ./brain stop --maintenant)")
        return 0
    subprocess.run(["systemctl", "stop", f"{RUNNER_UNIT}.service"], capture_output=True)
    units = subprocess.run(["systemctl", "list-units", "--plain", "--no-legend", f"{WORKER_UNIT_PREFIX}-*"],
                           capture_output=True, text=True).stdout.split()
    for u in [u for u in units if u.startswith(WORKER_UNIT_PREFIX)]:
        subprocess.run(["systemctl", "stop", u], capture_output=True)
    n = Queue(cfg.db_path).recover_running()
    if cfg.stop_path.exists():
        cfg.stop_path.unlink()
    print(f"✅ Robot Ouvrier arrêté tout de suite. {n} mission(s) en cours remise(s) dans la file (sans pénalité).")


def cmd_status(a):
    cfg = _cfg()
    q = Queue(cfg.db_path)
    pid = runner_pid(cfg.lock_path)
    print("═══ Fidia Brain — Robot Ouvrier ═══")
    print(f"Robot         : {'🟢 au travail (pid ' + str(pid) + ')' if pid else '⚪ à l’arrêt'}"
          + ("  · arrêt demandé, fin de la mission en cours" if pid and cfg.stop_path.exists() else ""))
    print(f"Activité      : {q.kv_get('runner_activity', '—')}")
    inside, until_end, _ = sacred_window(time.time())
    if inside:
        print(f"Pause de nuit : 🌙 créneau réservé 23:25–01:20 (reprise dans {int(until_end // 60)} min)")
    pause = float(q.kv_get("pause_until", 0) or 0)
    if pause > time.time():
        print(f"Carburant     : épuisé sur toutes les IA, reprise le {fmt_ts(pause)}")
    for lim in q.engine_limits():
        if lim.resume_at > time.time():
            print(f"Jauge vide    : {lim.engine} jusqu'au {fmt_ts(lim.resume_at)} — {lim.reason[:90]}")
    print("\nProjets :")
    for p in Registry(cfg.registry_path).projects():
        c = q.counts(p["id"])
        print(f"  • {p['id']:<22} {c.get('pending', 0)} en attente · {c.get('running', 0)} en cours · "
              f"{c.get('done', 0)} validées · {c.get('blocked', 0)} bloquées"
              + (f" · {c['review']} match(s) à départager" if c.get("review") else ""))
    alerts = q.events(5, kind="alert")
    if alerts:
        print(f"\n🚨 Alertes de sécurité récentes (détail : {cfg.alerts_path}) :")
        for e in alerts:
            print(f"  {fmt_ts(e['at'])}  {e['message'].splitlines()[0][:150]}")
    print("\nDerniers événements :")
    for e in reversed(q.events(a.n)):
        print(f"  {fmt_ts(e['at'])}  [{e['project_id'] or '—'}] {e['kind']:<16} {(e['message'] or '').splitlines()[0][:110]}")


def cmd_logs(a):
    cfg = _cfg()
    log = cfg.logs_dir / "runner.log"
    if not log.exists():
        print("Aucun journal pour l'instant.")
        return 0
    if a.suivre:
        os.execvp("tail", ["tail", "-n", str(a.n), "-F", str(log)])
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    print("\n".join(lines[-a.n:]))


# ---------------------------------------------------------------- moteurs
def _unavailable(cfg, names) -> dict:
    reg, q = Registry(cfg.registry_path), Queue(cfg.db_path)
    specs, out = reg.engines(), {}
    for n in names:
        spec = specs.get(n)
        if not spec:
            out[n] = "inconnu au registre"
        elif not engines_mod.available(spec):
            out[n] = "non installé"
        else:
            lim = q.engine_limit(n)
            if lim and lim.resume_at > time.time():
                out[n] = f"quota atteint, reprise le {fmt_ts(lim.resume_at)}"
    return out


def cmd_check_engines(a):
    cfg = _cfg()
    reg, q = Registry(cfg.registry_path), Queue(cfg.db_path)
    specs = reg.engines()
    print("═══ Moteurs d'IA de Fidia Brain ═══")
    all_ok = True
    for name, spec in specs.items():
        inf = engines_mod.info(name, spec)
        lim = q.engine_limit(name)
        limited = lim and lim.resume_at > time.time()
        icon = "🟢" if inf.installed and not limited else ("🟠" if inf.installed else "🔴")
        etat = ("non installé" if not inf.installed else
                f"quota atteint, reprise le {fmt_ts(lim.resume_at)}" if limited else "prêt")
        all_ok &= inf.installed and not limited
        print(f"{icon} {name:<8} {etat}")
        print(f"     version : {inf.version or '—'}   ·   modèle : {inf.model or '(défaut du moteur)'}")
        print(f"     binaire : {inf.binary or spec.get('cmd', ['?'])[0]}")
        if a.ping and inf.installed:
            print(f"     test réel : {_ping(cfg, name, spec)}")
    if not a.ping:
        print("\n(Test réel d'appel, qui consomme un tout petit peu de quota : ./brain check-engines --ping)")
    return 0 if all_ok else 1


def _ping(cfg, name, spec) -> str:
    d = cfg.var_dir / "ping"
    d.mkdir(parents=True, exist_ok=True)
    cmd, env, writable = engines_mod.build(spec, d)
    try:
        r = sandbox.run(cmd, cwd=str(d), env=env, stdin_text=engines_mod.encode_prompt(spec, engines_mod.PING_PROMPT),
                        timeout=180, sandbox=sandbox.systemd_available(), writable=writable, memory_max="1500M",
                        unset=engines_mod.unset_env(spec))
    except Exception as exc:
        return f"❌ lancement impossible : {exc}"
    text, no_answer = engines_mod.decode_output(spec, r.output)
    from . import quota
    rl = quota.detect(text, r.exit_code, r.timed_out)
    if rl:
        return f"🟠 limite de quota : {rl.reason[:120]}"
    if r.timed_out:
        return "❌ pas de réponse en 3 min"
    if r.exit_code != 0 or no_answer:
        return f"❌ erreur (code {r.exit_code}) : {' '.join(text.split())[-160:]}"
    last = next((ln.strip() for ln in reversed(text.splitlines()) if ln.strip()), "")
    return f"✅ répond en {r.duration:.0f} s : « {last[:60]} »"


# ---------------------------------------------------------------- veille des modèles
def cmd_check_models(a):
    cfg = _cfg()
    if a.appliquer:
        if "=" not in a.appliquer:
            print("❌ Format attendu : --appliquer moteur=modèle (ex. codex=gpt-6.4-astra)")
            return 2
        if sacred_window(time.time())[0]:
            print("🌙 Créneau sacré 23:25–01:20 : relancez après 01:20.")
            return 1
        engine, model = a.appliquer.split("=", 1)
        try:
            r = models_mod.apply(cfg, engine.strip(), model.strip())
        except models_mod.ApplyError as exc:
            print(f"❌ {exc}")
            return 1
        print(f"✅ {r['engine']} : {r['from']} → {r['to']} (testé avant et après ; sauvegarde {r['backup']}).")
        return 0
    if not a.sans_test and sacred_window(time.time())[0]:
        print("🌙 Créneau sacré 23:25–01:20 : pas de test réel ; relancez après 01:20 ou ajoutez --sans-test.")
        return 1
    rep = models_mod.check(cfg, do_ping=not a.sans_test)
    print(f"═══ Veille des modèles d'IA — {rep['checked_txt']} ═══")
    for name, e in rep["engines"].items():
        ok = (e.get("ping") or {}).get("ok")
        icon = "🔴" if not e["installed"] else ("🟢" if ok or ok is None else "🟠")
        print(f"{icon} {name:<8} actif : {e.get('active') or '—'}   (réglage : {e['configured']})")
        print(f"     version de l'outil : {e.get('cli_version') or '—'}")
        if e.get("ping") and not e["ping"].get("ok"):
            print(f"     test réel : {e['ping'].get('detail')}")
        if e.get("catalogue_note"):
            print(f"     note : {e['catalogue_note']}")
        if e.get("recommended"):
            print(f"     ⭐ nouveau modèle conseillé : {e['recommended']} — {e['recommended_why']}")
            print(f"        pour l'appliquer sans risque : ./brain check-models --appliquer {name}={e['recommended']}")
    print(f"\nRapport : {models_mod.status_path(cfg)} · prochaine vérification automatique : {rep['next_check_txt']}")
    return 0


# ---------------------------------------------------------------- compétition
def cmd_compete(a):
    cfg = _cfg()
    try:
        res = compete_mod.Competition(cfg, a.project_id, a.task_id,
                                      engines=a.moteurs.split(",") if a.moteurs else None,
                                      judge=a.arbitre or "auto", allow_three=a.trois, log=print).run()
    except (compete_mod.CompeteError, RunnerBusy) as exc:
        print(f"❌ {exc}")
        return 1
    print_competition(res)
    return 0 if res.winner else 1


def print_competition(res) -> None:
    print(f"\n═══ Compétition — projet {res.project_id} · tâche #{res.task_id} ═══")
    print(f"{'Moteur':<9} {'Statut':<15} {'Tests':<6} {'Fichiers':>8} {'Diff (+/-)':>12} {'Durée':>8}")
    for c in res.candidates:
        mark = "🏆" if c.engine == res.winner else "  "
        print(f"{mark}{c.engine:<7} {c.status:<15} {'OK' if c.verify_ok else '—':<6} {len(c.files):>8} "
              f"{('+' + str(c.insertions) + ' / -' + str(c.deletions)):>12} {int(c.duration_s // 60):>4}m{int(c.duration_s % 60):02d}s")
        if c.note:
            print(f"         ↳ {c.note[:150]}")
    print(f"\nDécision : {res.method}")
    print(f"Motif    : {res.reasons}")
    if res.winner:
        print("\nPour valider et fusionner le gagnant sur la branche du projet :")
        print(f"   ./brain compete-accept {res.project_id} {res.task_id} {res.winner}")
        others = [c.engine for c in res.candidates if c.valid and c.engine != res.winner]
        if others:
            print(f"   (ou choisir un autre candidat valide : {', '.join(others)})")
        print("Pour voir le code d'un candidat avant de choisir :")
        w = next(c for c in res.candidates if c.engine == res.winner)
        print(f"   git -C {w.worktree} show --stat HEAD")
        print(f"Pour tout abandonner : ./brain compete-abandon {res.project_id} {res.task_id}")
    else:
        print("\nAucun candidat valide : la tâche reste dans la file. Journaux : ./brain logs")
        print(f"Nettoyer les copies isolées : ./brain compete-abandon {res.project_id} {res.task_id}")


def cmd_compete_accept(a):
    cfg = _cfg()
    try:
        sha = compete_mod.accept(cfg, a.project_id, a.task_id, a.moteur, keep=a.garder)
    except (compete_mod.CompeteError, RunnerBusy) as exc:
        print(f"❌ {exc}")
        return 1
    print(f"✅ Gagnant {a.moteur} fusionné sur la branche du projet (commit {sha[:10]}), vérification relancée : OK.")
    print(f"   Tâche #{a.task_id} validée." + ("" if a.garder else " Copies isolées supprimées."))


def cmd_compete_abandon(a):
    cfg = _cfg()
    try:
        compete_mod.abandon(cfg, a.project_id, a.task_id)
    except (compete_mod.CompeteError, RunnerBusy) as exc:
        print(f"❌ {exc}")
        return 1
    print(f"✅ Compétition abandonnée, copies isolées supprimées ; tâche #{a.task_id} remise en attente si besoin.")


# ---------------------------------------------------------------- conseiller
def cmd_advise(a):
    cfg = _cfg()
    reg = Registry(cfg.registry_path)
    names = list(reg.engines())
    if a.projet:
        project = reg.get(a.projet)
        names = list(dict.fromkeys(list(project.get("engines", [])) + names))
    cat = metrics_mod.classify(a.tache)
    adv = metrics_mod.advise(metrics_mod.Metrics(cfg.metrics_path).runs(), cat, names, _unavailable(cfg, names))
    print(f"═══ Conseiller de moteur ═══\nTâche     : {a.tache}\nCatégorie : {metrics_mod.CATEGORY_FR.get(cat, cat)}\n")
    if not adv.ranking:
        print("❌ Aucun moteur disponible actuellement :")
    for i, (e, score, why) in enumerate(adv.ranking, 1):
        print(f"{i}. {e:<8} score {score:.2f}   {why}")
    for e, why in adv.unavailable:
        print(f"   {e:<8} écarté : {why}")
    if not adv.ranking:
        return 1
    print()
    pid = a.projet or "<projet>"
    if adv.duel:
        print(f"👉 Conseil : DUEL {adv.duel[0]} contre {adv.duel[1]} ({adv.why_duel}).")
        print(f"   ./brain add-task {pid} \"{a.tache[:60]}\"     puis     "
              f"./brain compete {pid} <numéro> --moteurs {adv.duel[0]},{adv.duel[1]}")
    else:
        best = adv.ranking[0][0]
        print(f"👉 Conseil : {best}.")
        print(f"   ./brain add-task {pid} \"{a.tache[:60]}\"  (le runner essaie les moteurs dans l'ordre du projet ;"
              f" mettre {best} en tête : moteurs: [{best}, …] dans projects.yaml)")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="brain", description="Fidia Brain : projets isolés, Robot Ouvrier, matchs entre IA et veille des modèles.")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("create-project", help="créer un nouvel univers projet isolé")
    s.add_argument("project_id", help="identifiant court : minuscules, chiffres, tirets (ex. veille-immo)")
    s.add_argument("--titre", help="titre lisible du projet")
    s.add_argument("--objectif", help="objectif en une ou deux phrases")
    s.add_argument("--verify-cmd", help="commande de vérification (défaut : tests unitaires du dossier tests/)")
    s.add_argument("--moteurs", help="ordre des moteurs, ex. claude,codex")
    s.add_argument("--tache", action="append", help="première(s) tâche(s) de la file (répétable)")
    s.add_argument("--allowed", action="append", help="restreindre l'écriture à ce sous-dossier (répétable)")
    s.add_argument("--app-url", help="adresse de l'application du projet (ex. https://fidia.cloud/mon-projet/)")
    s.add_argument("--app-label", help="libellé du bouton (défaut : « 🌐 Ouvrir l'interface du projet »)")
    s.set_defaults(func=cmd_create_project)

    s = sub.add_parser("import-zip", help="importer une archive .zip (contrôlée, jamais exécutée) et la comparer au projet")
    s.add_argument("project_id")
    s.add_argument("fichier", help="chemin de l'archive .zip (50 Mo au maximum)")
    s.add_argument("--moteur", default="claude", help="IA sans outils pour l'avis (défaut : claude)")
    s.add_argument("--sans-ia", dest="sans_ia", action="store_true", help="avis du pré-contrôle automatique seulement")
    s.add_argument("--mission", action="store_true", help="créer la mission d'intégration pour le Robot Ouvrier")
    s.add_argument("--nouveau-projet", dest="nouveau_projet", metavar="ID",
                   help="créer un nouveau projet depuis l'archive (git init + commit « import initial »)")
    s.add_argument("-n", type=int, default=30, help="nombre de fichiers différents affichés")
    s.set_defaults(func=cmd_import_zip)

    s = sub.add_parser("essai", help="🧪 essai de modèle : copie locale Git isolée, branche dédiée, rapport + .patch")
    s.add_argument("project_id")
    s.add_argument("consigne", help="ce que le modèle doit essayer (ex. « Ajouter l'export PDF du débriefing »)")
    s.add_argument("--moteur", default="claude", help="moteur d'IA (défaut : claude)")
    s.add_argument("--modele", help="modèle à essayer, si le moteur le permet (ex. gpt-6.3)")
    s.add_argument("--sujet", help="sujet court pour la branche essai/<modele>/<sujet> (défaut : début de la consigne)")
    s.add_argument("--delai", type=int, help="délai du moteur en secondes (défaut : task_timeout_s du projet)")
    s.add_argument("--sans-tests-avant", dest="sans_tests_avant", action="store_true",
                   help="ne pas lancer les tests de référence avant le modèle")
    s.add_argument("-n", type=int, default=30, help="nombre de fichiers affichés")
    s.set_defaults(func=cmd_essai)

    s = sub.add_parser("essais", help="lister les essais de modèle (rapports et .patch)")
    s.add_argument("project_id", nargs="?")
    s.set_defaults(func=cmd_essais)

    s = sub.add_parser("essai-nettoyer", help="supprimer la copie locale d'un essai (rapport et .patch conservés)")
    s.add_argument("project_id")
    s.add_argument("nom", help="nom de l'essai (voir « ./brain essais »)")
    s.set_defaults(func=cmd_essai_nettoyer)

    s = sub.add_parser("projects", help="lister les projets et les zones protégées")
    s.set_defaults(func=cmd_projects)

    s = sub.add_parser("add-task", help="ajouter une mission à la file d'un projet")
    s.add_argument("project_id")
    s.add_argument("titre", help="titre court de la tâche")
    s.add_argument("--description", help="consigne détaillée (sinon le titre sert de consigne)")
    s.add_argument("--priorite", type=int, default=100, help="plus petit = plus prioritaire (défaut 100)")
    s.add_argument("--verify-cmd", help="vérification propre à cette tâche")
    s.add_argument("--duree", help="durée estimée : « 5-10 min », « 10-15 min », « 30 min », « 1h » ou « +1h » "
                                   "(défaut : estimation automatique)")
    s.add_argument("--tache-longue", action="store_true",
                   help="⏳ ne pas couper trop tôt : délai étendu (30 min → 1 h, 1h → 2 h, +1h → 4 h), arrêt avant 23:25")
    s.set_defaults(func=cmd_add_task)

    s = sub.add_parser("tasks", help="lister les tâches")
    s.add_argument("project_id", nargs="?")
    s.add_argument("--statut", choices=list(STATUS_FR))
    s.add_argument("--details", action="store_true", help="afficher le dernier motif d'échec")
    s.set_defaults(func=cmd_tasks)

    s = sub.add_parser("retry", help="remettre en attente une tâche bloquée")
    s.add_argument("task_id", type=int)
    s.set_defaults(func=cmd_retry)

    s = sub.add_parser("cancel", help="annuler une tâche")
    s.add_argument("task_id", type=int)
    s.set_defaults(func=cmd_cancel)

    s = sub.add_parser("run", help="lancer le runner au premier plan (Ctrl+C pour couper)")
    s.add_argument("--projet", help="limiter à un projet")
    s.add_argument("--jusqu-a-vide", dest="jusqu_a_vide", action="store_true", help="s'arrêter quand la file est vide")
    s.add_argument("--cycles", type=int, help="nombre maximal de tâches à traiter")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("start", help="lancer le Robot Ouvrier en arrière-plan (recommandé)")
    s.add_argument("--projet", help="limiter à un projet")
    s.set_defaults(func=cmd_start)

    s = sub.add_parser("stop", help="arrêter proprement le Robot Ouvrier")
    s.add_argument("--maintenant", action="store_true", help="couper immédiatement (tâche en cours remise en file)")
    s.set_defaults(func=cmd_stop)

    s = sub.add_parser("status", help="état du Robot Ouvrier, des projets et de la jauge de carburant (quotas)")
    s.add_argument("-n", type=int, default=10, help="nombre d'événements affichés")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("logs", help="journal du runner")
    s.add_argument("-n", type=int, default=40)
    s.add_argument("--suivre", action="store_true", help="suivre en direct (Ctrl+C pour quitter)")
    s.set_defaults(func=cmd_logs)

    s = sub.add_parser("check-engines", help="disponibilité, version, modèle et quota de chaque moteur")
    s.add_argument("--ping", action="store_true", help="faire un vrai mini-appel à chaque moteur (consomme un peu de quota)")
    s.set_defaults(func=cmd_check_engines)

    s = sub.add_parser("check-models", help="veille des modèles d'IA : version active, nouveautés, mise à jour sûre")
    s.add_argument("--sans-test", dest="sans_test", action="store_true",
                   help="ne pas faire de mini-appel réel (aucun quota consommé)")
    s.add_argument("--appliquer", help="basculer un moteur sur un modèle, ex. codex=gpt-6.4-astra (testé avant/après)")
    s.set_defaults(func=cmd_check_models)

    s = sub.add_parser("compete", help="match : 2 ou 3 IA font la même mission en parallèle, vous choisissez le gagnant")
    s.add_argument("project_id")
    s.add_argument("task_id", type=int)
    s.add_argument("--moteurs", help="candidats, ex. claude,codex (défaut : les 2 premiers disponibles)")
    s.add_argument("--trois", action="store_true", help="autoriser 3 candidats (mémoire partagée entre eux)")
    s.add_argument("--arbitre", help="moteur arbitre, ou « grille » pour la grille objective (défaut : 3e moteur libre)")
    s.set_defaults(func=cmd_compete)

    s = sub.add_parser("compete-accept", help="choisir le gagnant d'un match et l'ajouter au projet")
    s.add_argument("project_id")
    s.add_argument("task_id", type=int)
    s.add_argument("moteur")
    s.add_argument("--garder", action="store_true", help="conserver les copies isolées après fusion")
    s.set_defaults(func=cmd_compete_accept)

    s = sub.add_parser("compete-abandon", help="abandonner une compétition et supprimer ses copies isolées")
    s.add_argument("project_id")
    s.add_argument("task_id", type=int)
    s.set_defaults(func=cmd_compete_abandon)

    s = sub.add_parser("advise", help="le Conseiller : quelle IA (ou quel match) pour cette mission ?")
    s.add_argument("--projet", help="projet concerné (ordre de ses moteurs)")
    s.add_argument("--tache", required=True, help="description de la tâche")
    s.set_defaults(func=cmd_advise)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args) or 0
    except (RegistryError, ValueError) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nInterrompu.")
        return 130
