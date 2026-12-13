"""Preuve : `create-project` crée un univers complet et refuse tout ce qui sortirait de son périmètre."""
import subprocess
import sys
import unittest

import yaml

from helpers import ROOT, BrainTestCase, git

from autopilot.create_project import create_project
from autopilot.registry import Registry, RegistryError
from autopilot.taskqueue import Queue


class CreateProjectTest(BrainTestCase):
    def test_univers_complet_en_une_action(self):
        info = create_project(self.cfg, "veille-immo", title="Veille immobilière", goal="Suivre les prix.")
        pdir = self.cfg.projects_root / "veille-immo"
        # Dossier isolé + fichiers de pilotage
        for name in ("PROJECT.md", "STATE.md", "AGENTS.md", "CLAUDE.md", ".gitignore", "tests/test_smoke.py"):
            self.assertTrue((pdir / name).is_file(), name)
        project_md = (pdir / "PROJECT.md").read_text()
        self.assertIn("Veille immobilière", project_md)
        self.assertIn("Suivre les prix.", project_md)
        self.assertIn(str(pdir), project_md)
        self.assertIn("Prochaine étape exacte", (pdir / "STATE.md").read_text())
        # Dépôt Git propre, sur la branche isolée du projet, avec un commit initial
        self.assertEqual(git(pdir, "rev-parse", "--abbrev-ref", "HEAD").strip(), "brain/veille-immo")
        self.assertEqual(git(pdir, "status", "--porcelain").strip(), "")
        self.assertIn("main", git(pdir, "branch"))
        # Registre
        p = Registry(self.cfg.registry_path).get("veille-immo")
        self.assertEqual(p["path"], str(pdir))
        self.assertEqual(p["allowed_paths"], [str(pdir)])
        self.assertEqual(p["branch"], "brain/veille-immo")
        # Première file de tâches
        tasks = Queue(self.cfg.db_path).list("veille-immo")
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0].status, "pending")
        self.assertEqual(info["task_ids"], [tasks[0].id])
        # La vérification par défaut passe dès la création
        r = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=pdir,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_taches_initiales_personnalisees(self):
        create_project(self.cfg, "site-vitrine", tasks=["Écrire la page d'accueil", "Ajouter un formulaire"])
        titles = [t.title for t in Queue(self.cfg.db_path).list("site-vitrine")]
        self.assertEqual(titles, ["Écrire la page d'accueil", "Ajouter un formulaire"])

    def test_identifiants_invalides_refuses(self):
        for bad in ("../evil", "Fidia", "a", "x/y", "-abc", "projet_1", "", "a" * 41):
            with self.assertRaises(RegistryError, msg=bad):
                create_project(self.cfg, bad)
        self.assertEqual(list(self.cfg.projects_root.glob("*")) if self.cfg.projects_root.exists() else [], [])

    def test_doublon_refuse_sans_ecrasement(self):
        create_project(self.cfg, "alpha")
        marker = self.cfg.projects_root / "alpha" / "STATE.md"
        before = marker.read_text()
        with self.assertRaises(RegistryError):
            create_project(self.cfg, "alpha")
        self.assertEqual(marker.read_text(), before)

    def test_dossier_existant_non_declare_refuse(self):
        (self.cfg.projects_root / "beta").mkdir(parents=True)
        (self.cfg.projects_root / "beta" / "precieux.txt").write_text("ne pas toucher")
        with self.assertRaises(RegistryError):
            create_project(self.cfg, "beta")
        self.assertEqual((self.cfg.projects_root / "beta" / "precieux.txt").read_text(), "ne pas toucher")
        self.assertEqual(Registry(self.cfg.registry_path).projects(), [])

    def test_racine_dans_une_zone_protegee_refusee(self):
        self.cfg.projects_root = self.protected / "projects"
        with self.assertRaises(RegistryError):
            create_project(self.cfg, "gamma")
        self.assertFalse((self.protected / "projects").exists())
        self.assertEqual(git(self.protected, "status", "--porcelain").strip(), "")

    def test_allowed_paths_hors_univers_refuses(self):
        with self.assertRaises(RegistryError):
            create_project(self.cfg, "delta", allowed_paths=[str(self.protected)])
        with self.assertRaises(RegistryError):
            create_project(self.cfg, "delta", allowed_paths=["../../horizon"])
        self.assertFalse((self.cfg.projects_root / "delta").exists())

    def test_allowed_paths_restreints_gardent_state(self):
        info = create_project(self.cfg, "epsilon", allowed_paths=["src"])
        pdir = self.cfg.projects_root / "epsilon"
        self.assertEqual(info["allowed_paths"], [str(pdir / "STATE.md"), str(pdir / "src")])

    def test_moteur_inconnu_refuse(self):
        with self.assertRaises(RegistryError):
            create_project(self.cfg, "zeta", engines=["inexistant"])
        self.assertFalse((self.cfg.projects_root / "zeta").exists())

    def test_commande_cli(self):
        r = subprocess.run([str(ROOT / "brain"), "create-project", "cli-demo", "--titre", "Démo CLI",
                            "--tache", "Première tâche"], env=self.env(), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("Projet « cli-demo » créé", r.stdout)
        self.assertTrue((self.cfg.projects_root / "cli-demo" / ".git").is_dir())
        data = yaml.safe_load(self.cfg.registry_path.read_text())
        self.assertEqual([p["id"] for p in data["projects"]], ["cli-demo"])
        r = subprocess.run([str(ROOT / "brain"), "create-project", "cli-demo"], env=self.env(),
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("existe déjà", r.stderr)


if __name__ == "__main__":
    unittest.main()
