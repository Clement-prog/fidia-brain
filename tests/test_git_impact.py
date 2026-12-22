"""Preuve : durcissement Git de create-project (gitignore, github_repo, impact_rules, gabarits)
et synchronisation GitHub anti-secrets (ops/sync_github_all.py, dont le mode --dry-run)."""
import contextlib
import importlib.util
import io
import subprocess
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import yaml

from helpers import ROOT, BrainTestCase, git

from autopilot import create_project as cp
from autopilot.create_project import create_project
from autopilot.registry import Registry

_spec = importlib.util.spec_from_file_location("sync_github_all", ROOT / "ops" / "sync_github_all.py")
sync = importlib.util.module_from_spec(_spec)
sys.modules["sync_github_all"] = sync          # requis par @dataclass
_spec.loader.exec_module(sync)

# Faux secrets construits par morceaux : ce fichier ne doit jamais déclencher lui-même l'alerte.
FAKE_OPENAI = "s" + "k-" + "Zq8" * 12
FAKE_GOOGLE = "AI" + "za" + "Sy" + "B7" * 17
FAKE_PPLX = "pp" + "lx-" + "a1B2" * 10
FAKE_GHP = "gh" + "p_" + "Q9w" * 13
PEM_HEADER = "-----BEGIN RSA PRIV" + "ATE KEY-----"
FAKE_PEM = PEM_HEADER + "\\n" + "MIIEowIBAAKCAQEA" + "q7Bz9Kp2" * 8     # en-tête + corps encodé (factice)


class CreateProjectGitImpactTest(BrainTestCase):
    def test_gitignore_bloque_secrets_bases_et_sauvegardes(self):
        create_project(self.cfg, "garde-git")
        pdir = self.cfg.projects_root / "garde-git"
        content = (pdir / ".gitignore").read_text().splitlines()
        for pat in (".env*", "*.pem", "*.key", "*.sqlite*", "*.db*", "*.zip", "*.log", "*.bak*", "__pycache__/",
                    ".pytest_cache/", ".venv/", "data/*.db", "data/*.sqlite*", "history/"):
            self.assertIn(pat, content)
        for name in (".env", ".env.local", "cle.pem", "id.key", "base.sqlite3", "data/x.db", "a.db-wal",
                     "export.zip", "run.log", "app.py.bak-2026", "history/h.json"):
            r = subprocess.run(["git", "-C", str(pdir), "check-ignore", "-q", "--no-index", name])
            self.assertEqual(r.returncode, 0, f"{name} devrait être ignoré")
        r = subprocess.run(["git", "-C", str(pdir), "check-ignore", "-q", "--no-index", "app.py"])
        self.assertEqual(r.returncode, 1)

    def test_registre_github_repo_et_impact_rules(self):
        info = create_project(self.cfg, "carto-impact", app_url="https://fidia.cloud/carto/")
        self.assertEqual(info["github_repo"], "git@github.com:Clement-prog/carto-impact.git")
        p = Registry(self.cfg.registry_path).get("carto-impact")
        self.assertEqual(p["github_repo"], "git@github.com:Clement-prog/carto-impact.git")
        rules = p["impact_rules"]
        self.assertEqual(set(rules), {"systemd_service", "caddy_route", "shared_dependencies", "sensitive_patterns"})
        self.assertIsNone(rules["systemd_service"])
        self.assertEqual(rules["caddy_route"], "https://fidia.cloud/carto/")
        self.assertEqual(rules["shared_dependencies"], [])
        for pat in (".env*", "*.sqlite*", "*.bak*", "history/"):
            self.assertIn(pat, rules["sensitive_patterns"])

    def test_proprietaire_github_lu_dans_les_defaults(self):
        data = yaml.safe_load(self.cfg.registry_path.read_text())
        data["defaults"]["github_owner"] = "AutreCompte"
        self.cfg.registry_path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
        info = create_project(self.cfg, "proprio")
        self.assertEqual(info["github_repo"], "git@github.com:AutreCompte/proprio.git")

    def test_sans_gh_remote_origin_et_commande_consignee(self):
        create_project(self.cfg, "sans-gh")
        pdir = self.cfg.projects_root / "sans-gh"
        self.assertEqual(git(pdir, "remote", "get-url", "origin").strip(), "git@github.com:Clement-prog/sans-gh.git")
        state = (pdir / "STATE.md").read_text()
        self.assertIn("gh repo create Clement-prog/sans-gh --private", state)
        self.assertIn("push -u origin brain/sans-gh", state)
        self.assertEqual(git(pdir, "status", "--porcelain").strip(), "")   # note commitée avec l'init

    def test_avec_gh_authentifie_depot_prive_cree(self):
        calls = []

        def fake_create(owner, pid, target):
            calls.append((owner, pid))
            subprocess.run(["git", "-C", str(target), "remote", "add", "origin",
                            f"git@github.com:{owner}/{pid}.git"], check=True)
            return True, ""

        with mock.patch.object(cp, "_gh_ready", return_value=True), \
                mock.patch.object(cp, "_gh_create_repo", side_effect=fake_create):
            create_project(self.cfg, "avec-gh")
        pdir = self.cfg.projects_root / "avec-gh"
        self.assertEqual(calls, [("Clement-prog", "avec-gh")])
        self.assertNotIn("gh repo create", (pdir / "STATE.md").read_text())
        self.assertEqual(git(pdir, "remote").split(), ["origin"])

    def test_gh_desactive_dans_les_tests(self):
        self.assertFalse(cp._gh_ready())

    def test_gabarits_controle_impact_et_audits_externes(self):
        create_project(self.cfg, "gabarits")
        pdir = self.cfg.projects_root / "gabarits"
        for name in ("AGENTS.md", "PROJECT.md"):
            text = (pdir / name).read_text()
            self.assertIn("Contrôle d'impact pré-clôture", text, name)
            self.assertIn("Intégration d'audits externes (Gemini / ChatGPT)", text, name)
            self.assertIn("audit/", text, name)
            self.assertNotIn("$", text.replace("$ ", ""), name)   # aucune variable de gabarit oubliée
        agents = (pdir / "AGENTS.md").read_text()
        for mot in ("systemctl is-active", "Caddy", "PRIVATE KEY", "git push origin brain/gabarits"):
            self.assertIn(mot, agents)
        self.assertIn("Contrôle d'impact pré-clôture", cp.FIRST_TASK_PROMPT)
        self.assertIn("audit/", cp.FIRST_TASK_PROMPT)


class SyncGithubTest(BrainTestCase):
    def setUp(self):
        super().setUp()
        self.report = self.tmp / "report.md"

    def make_repo(self, pid, auto_push=True, with_origin=True, extra=None):
        pdir = self.tmp / "repos" / pid
        pdir.mkdir(parents=True)
        (pdir / "README.md").write_text("ok\n")
        git(pdir, "init", "-q", "-b", "main")
        git(pdir, "add", "-A")
        git(pdir, "commit", "-q", "-m", "init")
        if with_origin:
            bare = self.tmp / "remotes" / f"{pid}.git"
            bare.parent.mkdir(exist_ok=True)
            subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
            git(pdir, "remote", "add", "origin", str(bare))
            git(pdir, "push", "-q", "origin", "main")
        with Registry(self.cfg.registry_path).edit() as d:
            d["projects"].append({"id": pid, "path": str(pdir), "branch": "main", "status": "active",
                                  "auto_push": auto_push, **(extra or {})})
        return pdir

    def commit(self, pdir, name, content, msg="travail"):
        f = pdir / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content)
        git(pdir, "add", "-f", name)
        git(pdir, "commit", "-q", "-m", msg)

    def run_sync(self, *extra):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return sync.main(["--registry", str(self.cfg.registry_path), "--report", str(self.report), *extra])

    def remote_head(self, pid):
        return git(self.tmp / "remotes" / f"{pid}.git", "rev-parse", "main").strip()

    def test_dry_run_ne_pousse_rien(self):
        pdir = self.make_repo("sain")
        before = self.remote_head("sain")
        self.commit(pdir, "app.py", "print('ok')\n")
        self.assertEqual(self.run_sync("--dry-run"), 0)
        self.assertEqual(self.remote_head("sain"), before)
        rep = self.report.read_text()
        self.assertIn("DRY-RUN", rep)
        self.assertIn("pousserait 1 commit", rep)

    def test_push_des_commits_valides_sans_git_add(self):
        pdir = self.make_repo("sain")
        self.commit(pdir, "app.py", "print('ok')\n")
        (pdir / "brouillon.txt").write_text("non suivi")
        self.assertEqual(self.run_sync(), 0)
        self.assertEqual(self.remote_head("sain"), git(pdir, "rev-parse", "HEAD").strip())
        self.assertIn("?? brouillon.txt", git(pdir, "status", "--porcelain"))   # jamais de git add
        self.assertIn("poussé", self.report.read_text())
        self.assertEqual(self.run_sync(), 0)                                    # idempotent
        self.assertIn("à jour", self.report.read_text())

    def test_secret_dans_un_commit_bloque_le_push(self):
        for i, secret in enumerate((FAKE_OPENAI, FAKE_GOOGLE, FAKE_PPLX, FAKE_GHP, FAKE_PEM)):
            pid = f"fuite{i}"
            pdir = self.make_repo(pid)
            before = self.remote_head(pid)
            self.commit(pdir, "config.py", f"CLE = '{secret}'\n")
            self.assertEqual(self.run_sync("--project", pid), 1, secret[:6])
            self.assertEqual(self.remote_head(pid), before)
            rep = self.report.read_text()
            self.assertIn("BLOQUÉ", rep)
            self.assertIn("config.py", rep)
            self.assertNotIn(secret, rep)          # jamais la valeur du secret dans le rapport

    def test_fichiers_sensibles_bloques(self):
        for i, name in enumerate((".env", "data/base.sqlite3", "clients.db", "serveur.pem", "history/x.json")):
            pid = f"fichier{i}"
            pdir = self.make_repo(pid, extra={"impact_rules": {"sensitive_patterns": ["history/"]}})
            before = self.remote_head(pid)
            self.commit(pdir, name, "contenu\n")
            self.assertEqual(self.run_sync("--project", pid), 1, name)
            self.assertEqual(self.remote_head(pid), before, name)
            self.assertIn("fichier sensible", self.report.read_text())

    def test_secret_deja_dans_l_index_bloque_meme_sans_commit_nouveau(self):
        pdir = self.make_repo("ancien")
        self.commit(pdir, "vieux.py", f"K = '{FAKE_GHP}'\n")
        git(pdir, "push", "-q", "origin", "main")
        self.assertEqual(self.run_sync("--dry-run"), 1)
        self.assertIn("index : jeton GitHub", self.report.read_text())

    def test_faux_jetons_de_test_toleres(self):
        pdir = self.make_repo("tests-ok")
        self.commit(pdir, "tests/test_x.py", "CLE = 'sk-test-SECRET-1234567890'\nK = 'sk-fake-abcdefghijklmnopqrst'\n")
        self.assertEqual(self.run_sync("--dry-run"), 0)
        self.assertIn("SAIN", self.report.read_text())

    def test_cle_privee_exige_un_vrai_corps_de_cle(self):
        """Un en-tête `PRIVATE KEY` seul (fixture de test) ne bloque pas ; en-tête + corps encodé bloque."""
        body = "MIIEowIBAAKCAQEA" + "q7Bz9Kp2" * 8
        self.assertFalse(sync.has_private_key(PEM_HEADER))
        self.assertFalse(sync.has_private_key(f'yes = [(b"{PEM_HEADER}", ".md")]'))
        self.assertFalse(sync.has_private_key(PEM_HEADER + "\n" + "x" * 64))        # corps factice manifeste
        self.assertTrue(sync.has_private_key(PEM_HEADER + "\n" + body + "\n" + body))
        self.assertTrue(sync.has_private_key(PEM_HEADER + "\\n" + body))          # « \n » échappé (JSON)
        self.assertTrue(sync.has_private_key(PEM_HEADER + "\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,AB12\n\n"
                                             + body))
        # dépôt : l'en-tête seul passe, dans un commit comme dans l'index
        pdir = self.make_repo("entete-seul")
        self.commit(pdir, "tests/test_x.py", f'yes = [(b"{PEM_HEADER}", ".md")]\n')
        self.assertEqual(self.run_sync("--dry-run"), 0)
        self.assertIn("SAIN", self.report.read_text())
        # vraie clé sur plusieurs lignes ajoutées : bloquée (commit et index), sans recopier la valeur
        pdir = self.make_repo("vraie-cle")
        before = self.remote_head("vraie-cle")
        self.commit(pdir, "deploy/id_rsa.txt", f"{PEM_HEADER}\n{body}\n{body}\n-----END RSA PRIV" + "ATE KEY-----\n")
        self.assertEqual(self.run_sync("--project", "vraie-cle"), 1)
        self.assertEqual(self.remote_head("vraie-cle"), before)
        rep = self.report.read_text()
        self.assertIn("commit", rep)
        self.assertIn("index : clé privée (PRIVATE KEY) dans `deploy/id_rsa.txt:1`", rep)
        self.assertNotIn(body, rep)

    def test_env_example_tolere(self):
        pdir = self.make_repo("exemple")
        self.commit(pdir, ".env.example", "API_KEY=\n")
        self.assertEqual(self.run_sync("--dry-run"), 0)

    def test_auto_push_desactive_et_sans_origin(self):
        pdir = self.make_repo("manuel", auto_push=False)
        before = self.remote_head("manuel")
        self.commit(pdir, "app.py", "x = 1\n")
        self.make_repo("local", with_origin=False)
        self.assertEqual(self.run_sync(), 0)
        self.assertEqual(self.remote_head("manuel"), before)
        rep = self.report.read_text()
        self.assertIn("auto_push désactivé", rep)
        self.assertIn("pas de remote origin", rep)

    def test_chemin_protege_jamais_touche(self):
        git(self.protected, "remote", "add", "origin", str(self.tmp / "nulle-part.git"))
        with Registry(self.cfg.registry_path).edit() as d:
            d["projects"].append({"id": "horizon", "path": str(self.protected), "branch": "main",
                                  "status": "active", "auto_push": True})
        self.assertEqual(self.run_sync(), 0)
        self.assertIn("chemin protégé", self.report.read_text())

    def test_creneau_sacre(self):
        paris = ZoneInfo("Europe/Paris")
        self.assertTrue(sync.in_sacred_slot(datetime(2026, 12, 14, 23, 30, tzinfo=paris)))
        self.assertTrue(sync.in_sacred_slot(datetime(2026, 12, 14, 0, 10, tzinfo=paris)))
        self.assertTrue(sync.in_sacred_slot(datetime(2026, 12, 14, 1, 10, tzinfo=paris)))
        self.assertFalse(sync.in_sacred_slot(datetime(2026, 12, 14, 1, 20, tzinfo=paris)))
        self.assertFalse(sync.in_sacred_slot(datetime(2026, 12, 14, 2, 10, tzinfo=paris)))
        self.assertFalse(sync.in_sacred_slot(datetime(2026, 12, 14, 23, 10, tzinfo=paris)))

    def test_projet_inconnu_refuse(self):
        self.assertEqual(self.run_sync("--dry-run", "--project", "inexistant"), 2)

    def test_script_executable_en_ligne_de_commande(self):
        self.make_repo("cli")
        r = subprocess.run([str(ROOT / "ops" / "sync_github_all.py"), "--dry-run", "--registry",
                            str(self.cfg.registry_path), "--report", str(self.report)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("SAIN", r.stdout)


if __name__ == "__main__":
    unittest.main()
