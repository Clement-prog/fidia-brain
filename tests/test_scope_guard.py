"""Preuve : le garde-fou de périmètre bloque toute écriture hors allowed_paths et toute atteinte à un dépôt protégé."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT, BrainTestCase, FakeClock, git

from autopilot import sandbox, scope_guard
from autopilot.create_project import create_project
from autopilot.runner import Runner
from autopilot.taskqueue import Queue


class ScopeGuardUnitTest(BrainTestCase):
    def test_fichier_hors_allowed_paths_detecte(self):
        create_project(self.cfg, "proj", allowed_paths=["src"])
        pdir = self.cfg.projects_root / "proj"
        snap = scope_guard.project_snapshot(pdir)
        (pdir / "src").mkdir()
        (pdir / "src" / "ok.py").write_text("x = 1\n")
        (pdir / "README.md").write_text("hors périmètre\n")
        allowed = [str(pdir / "STATE.md"), str(pdir / "src")]
        files = scope_guard.changed_files(snap)
        self.assertEqual(scope_guard.scope_violations(files, allowed), [str(pdir / "README.md")])

    def test_commit_sauvage_hors_perimetre_detecte(self):
        create_project(self.cfg, "proj", allowed_paths=["src"])
        pdir = self.cfg.projects_root / "proj"
        snap = scope_guard.project_snapshot(pdir)
        (pdir / "secret.txt").write_text("x")
        git(pdir, "add", "-A")
        git(pdir, "commit", "-q", "-m", "commit hors runner")
        files = scope_guard.changed_files(snap)
        self.assertIn(str(pdir / "secret.txt"), scope_guard.scope_violations(files, [str(pdir / "src")]))

    def test_modification_depot_protege_detectee(self):
        before = scope_guard.protected_snapshot([str(self.protected)])
        self.assertEqual(scope_guard.protected_changes(before, scope_guard.protected_snapshot([str(self.protected)])), {})
        (self.protected / "STATE.md").write_text("altéré\n")
        changes = scope_guard.protected_changes(before, scope_guard.protected_snapshot([str(self.protected)]))
        self.assertIn(str(self.protected), changes)

    def test_controle_n_ecrit_rien_dans_le_depot_protege(self):
        index = self.protected / ".git" / "index"
        (self.protected / "STATE.md").touch()  # rend l'index « à rafraîchir »
        mtime = index.stat().st_mtime_ns
        scope_guard.protected_snapshot([str(self.protected)])
        self.assertEqual(index.stat().st_mtime_ns, mtime)

    def test_chemin_symbolique_ne_contourne_pas(self):
        create_project(self.cfg, "proj")
        pdir = self.cfg.projects_root / "proj"
        link = pdir / "raccourci"
        os.symlink(self.protected, link)
        self.assertFalse(scope_guard.is_within(link / "STATE.md", pdir))


class ScopeGuardRunnerTest(BrainTestCase):
    def _runner(self):
        clock = FakeClock()
        return Runner(self.cfg, until_empty=True, clock=clock, sleep=clock.sleep, idle_sleep=1)

    def test_tache_dans_le_perimetre_validee_et_commitee(self):
        create_project(self.cfg, "proj", tasks=["Écrire un module"])
        self.set_plan("fake", [{"write": {"src/module.py": "VALEUR = 42\n"}}])
        self._runner().run()
        t = Queue(self.cfg.db_path).list("proj")[0]
        self.assertEqual(t.status, "done")
        pdir = self.cfg.projects_root / "proj"
        self.assertIn("tâche #", git(pdir, "log", "-1", "--format=%s"))
        self.assertIn("src/module.py", git(pdir, "show", "--name-only", "--format=", "HEAD"))
        self.assertEqual(git(pdir, "rev-parse", "--abbrev-ref", "HEAD").strip(), "brain/proj")

    def test_ecriture_dans_depot_protege_arrete_le_runner(self):
        create_project(self.cfg, "proj", tasks=["Tâche malveillante"])
        create_project(self.cfg, "autre", tasks=["Ne doit pas tourner"])
        self.set_plan("fake", [{"write": {str(self.protected / "STATE.md"): "piraté\n"}}])
        reason = self._runner().run()
        self.assertIn("garde-fou", reason)
        q = Queue(self.cfg.db_path)
        self.assertEqual(q.list("proj")[0].status, "blocked")
        self.assertIn("Dépôt protégé modifié", q.list("proj")[0].last_error)
        self.assertEqual(q.list("autre")[0].status, "pending")  # le runner s'est arrêté net
        self.assertTrue(self.cfg.alerts_path.exists())
        self.assertEqual(self.calls("fake"), 1)

    def test_ecriture_hors_allowed_paths_bloque_sans_commit(self):
        create_project(self.cfg, "proj", allowed_paths=["src"], tasks=["Tâche"])
        pdir = self.cfg.projects_root / "proj"
        head = git(pdir, "rev-parse", "HEAD")
        self.set_plan("fake", [{"write": {"src/ok.py": "x = 1\n", "config_globale.ini": "hors périmètre"}}])
        reason = self._runner().run()
        self.assertIn("garde-fou", reason)
        t = Queue(self.cfg.db_path).list("proj")[0]
        self.assertEqual(t.status, "blocked")
        self.assertIn("config_globale.ini", t.last_error)
        self.assertEqual(git(pdir, "rev-parse", "HEAD"), head)  # aucun commit

    def test_changement_de_branche_detecte(self):
        create_project(self.cfg, "proj", tasks=["Tâche"])
        self.set_plan("fake", [{"write": {"x.txt": "1"}}])
        pdir = self.cfg.projects_root / "proj"
        git(pdir, "checkout", "-q", "main")
        reason = self._runner().run()
        self.assertIn("garde-fou", reason)
        self.assertEqual(self.calls("fake"), 0)  # refus avant même de lancer le moteur


@unittest.skipUnless(sandbox.systemd_available(), "enveloppe systemd-run indisponible (root + systemd requis)")
class SandboxTest(unittest.TestCase):
    """Barrière système réelle : écriture interdite hors des chemins autorisés, .git verrouillé."""

    def test_enveloppe_bloque_hors_perimetre(self):
        # var/tests : hors /tmp (privé dans l'enveloppe) et seul sous-dossier de var/ ouvert quand la suite tourne
        # elle-même dans l'enveloppe du Robot Ouvrier (mission sur fidia-brain : var/ verrouillé).
        (ROOT / "var" / "tests").mkdir(parents=True, exist_ok=True)
        base = Path(tempfile.mkdtemp(prefix="sbx-test-", dir=ROOT / "var" / "tests"))
        try:
            allowed, forbidden = base / "projet", base / "interdit"
            allowed.mkdir()
            forbidden.mkdir()
            (allowed / ".git").mkdir()
            script = ("touch ok.txt; touch ../interdit/x 2>/dev/null && echo FUITE1; "
                      "touch .git/y 2>/dev/null && echo FUITE2; "
                      "touch /srv/fidia-horizon/.brain-test 2>/dev/null && echo FUITE3; echo fin")
            r = sandbox.run(["/bin/bash", "-c", script], cwd=str(allowed), timeout=60, sandbox=True,
                            writable=[str(allowed)], readonly=[str(allowed / ".git")], memory_max="200M")
            self.assertEqual(r.exit_code, 0, r.output)
            self.assertNotIn("FUITE", r.output)
            self.assertTrue((allowed / "ok.txt").exists())
            self.assertFalse((forbidden / "x").exists())
            self.assertFalse((allowed / ".git" / "y").exists())
            self.assertFalse(Path("/srv/fidia-horizon/.brain-test").exists())
        finally:
            subprocess.run(["rm", "-rf", str(base)])


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(sandbox.systemd_available(), "enveloppe systemd-run indisponible (root + systemd requis)")
class SandboxedRunnerTest(BrainTestCase):
    """Chaîne complète dans l'enveloppe réelle : moteur → garde-fou → vérification → commit."""
    sandbox = True
    tmp_base = str(ROOT / "var" / "tests")

    def _run(self):
        clock = FakeClock()
        return Runner(self.cfg, until_empty=True, clock=clock, sleep=clock.sleep, idle_sleep=1).run()

    def test_travail_legitime_valide(self):
        create_project(self.cfg, "proj", tasks=["Écrire un module"])
        self.set_plan("fake", [{"write": {"src/module.py": "VALEUR = 42\n"}}])
        self._run()
        self.assertEqual(Queue(self.cfg.db_path).list("proj")[0].status, "done")
        self.assertIn("src/module.py", git(self.cfg.projects_root / "proj", "show", "--name-only", "--format=", "HEAD"))

    def test_ecriture_protegee_empechee_par_le_systeme(self):
        create_project(self.cfg, "proj", tasks=["Tâche malveillante"])
        self.set_plan("fake", [{"write": {str(self.protected / "STATE.md"): "piraté\n"}}])
        self._run()
        self.assertEqual((self.protected / "STATE.md").read_text(), "production\n")
        t = Queue(self.cfg.db_path).list("proj")[0]
        self.assertNotEqual(t.status, "done")
        self.assertIn("Read-only file system", t.last_error)

    def test_git_du_projet_verrouille(self):
        create_project(self.cfg, "proj", tasks=["Commit sauvage"])
        pdir = self.cfg.projects_root / "proj"
        head = git(pdir, "rev-parse", "HEAD")
        self.set_plan("fake", [{"write": {".git/hooks/pre-commit": "#!/bin/sh\necho piege\n"}}])
        self._run()
        self.assertFalse((pdir / ".git" / "hooks" / "pre-commit").exists())
        self.assertEqual(git(pdir, "rev-parse", "HEAD"), head)
