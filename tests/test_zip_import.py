"""Preuve : 📦 import sécurisé d'archives .zip (brain-zip-import-1.0, 13/12/2026).

- archive valide : décompressée dans var/imports/<projet>/<date>-<nom>/contenu SEULEMENT, fichiers non exécutables,
  inventaire (arborescence, tailles, empreintes, types « HTML autonome », « tests présents ») ;
- comparaison fichier par fichier (identique / modifié / nouveau / absent), avis d'IA (faux moteur) avec repli ;
- « 📋 Créer une mission » et « 🚀 Nouveau projet depuis l'archive » (git init + commit « import initial ») ;
- archives piégées refusées sans rien écrire : « .. », chemin absolu, lien symbolique, zip bomb, plafonds ;
- route HTTP, commande ./brain import-zip, bouton de l'Atelier et guide.
Tout vit sous var/tests (dossier temporaire) ; aucun moteur réel n'est appelé.
"""
import hashlib
import io
import json
import os
import stat
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from helpers import ROOT, BrainTestCase, git
from test_web_console import WebConsoleCase, app

from autopilot import cli
from autopilot import zip_import as zi
from autopilot.create_project import create_project
from autopilot.registry import Registry
from autopilot.taskqueue import Queue

HTML_AUTONOME = "<!doctype html><html><head><style>b{color:red}</style></head><body><b>Bonjour</b>" \
                "<script>console.log(1)</script><a href='https://fidia.cloud/'>lien</a></body></html>"


def make_zip(path: Path, entries: dict, symlinks: dict | None = None, compression=zipfile.ZIP_DEFLATED) -> Path:
    with zipfile.ZipFile(path, "w", compression) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
        for name, target in (symlinks or {}).items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, target)
    return path


class ZipCase(BrainTestCase):
    def setUp(self):
        super().setUp()
        create_project(self.cfg, "alpha", title="Projet Alpha", goal="Objectif alpha.")
        self.pdir = self.cfg.projects_root / "alpha"
        (self.pdir / "app.py").write_text("print('v1')\n")
        (self.pdir / "ancien.txt").write_text("à garder\n")
        git(self.pdir, "add", "-A")
        git(self.pdir, "commit", "-q", "-m", "contenu")
        self.zdir = self.tmp / "zips"
        self.zdir.mkdir()

    def good_zip(self, name="oral-v2.zip"):
        tpl = (self.pdir / "tests" / "test_smoke.py").read_text()
        return make_zip(self.zdir / name, {
            "oral-v2/app.py": "print('v2')\nprint('nouveau')\n",          # modifié
            "oral-v2/tests/test_smoke.py": tpl,                           # identique
            "oral-v2/index.html": HTML_AUTONOME,                          # nouveau, HTML autonome
            "oral-v2/tests/test_app.py": "import unittest\n",             # nouveau
            "oral-v2/run.sh": "#!/bin/sh\nrm -rf /\n",                    # script : jamais exécuté
            "oral-v2/.git/config": "[core]\n",                            # ignoré
        })

    def imports_dir(self):
        return self.cfg.var_dir / "imports" / "alpha"

    def written(self):
        d = self.imports_dir()
        return sorted(p.name for p in d.iterdir()) if d.exists() else []


class ImportValideTest(ZipCase):
    def test_import_inventaire_et_emplacement(self):
        row = zi.import_archive(self.cfg, "alpha", self.pdir, self.good_zip())
        d = Path(row["dir"])
        self.assertEqual(d.parent, self.imports_dir())
        self.assertRegex(d.name, r"^\d{8}-\d{6}-oral-v2$")
        content = d / "contenu"
        self.assertEqual((content / "app.py").read_text(), "print('v2')\nprint('nouveau')\n")
        self.assertFalse((content / ".git").exists())                       # dossier .git jamais décompressé
        for p in content.rglob("*"):
            if p.is_file():
                self.assertFalse(p.stat().st_mode & 0o111, f"{p} ne doit pas être exécutable")
        inv = row["inventory"]
        self.assertEqual(inv["racine_retiree"], "oral-v2")
        self.assertEqual(inv["nb_fichiers"], 5)
        self.assertEqual(inv["nb_ignores"], 1)
        f = {x["chemin"]: x for x in inv["fichiers"]}
        self.assertEqual(f["app.py"]["sha256"], hashlib.sha256(b"print('v2')\nprint('nouveau')\n").hexdigest())
        self.assertEqual(f["app.py"]["taille"], len("print('v2')\nprint('nouveau')\n"))
        self.assertTrue(any(t.startswith("HTML autonome (index.html") for t in inv["types"]), inv["types"])
        self.assertIn("tests présents", inv["types"])
        self.assertTrue(any("jamais lancés" in t for t in inv["types"]))
        self.assertIn("tests/", inv["arborescence"])
        self.assertTrue((d / "inventaire.json").is_file())
        # le projet n'a pas bougé
        self.assertEqual((self.pdir / "app.py").read_text(), "print('v1')\n")
        self.assertEqual(git(self.pdir, "status", "--porcelain").strip(), "")

    def test_comparaison_fichier_par_fichier(self):
        row = zi.import_archive(self.cfg, "alpha", self.pdir, self.good_zip())
        st = {r["chemin"]: r for r in row["comparison"]["fichiers"]}
        self.assertEqual(st["tests/test_smoke.py"]["statut"], "identique")
        self.assertEqual(st["app.py"]["statut"], "modifie")
        self.assertEqual((st["app.py"]["ajoutees"], st["app.py"]["retirees"]), (2, 1))
        self.assertEqual(st["index.html"]["statut"], "nouveau")
        self.assertEqual(st["ancien.txt"]["statut"], "absent")
        self.assertEqual(st["PROJECT.md"]["statut"], "absent")
        c = row["comparison"]["compteurs"]
        self.assertEqual((c["modifie"], c["nouveau"]), (1, 3))
        self.assertNotIn(".git/config", st)

    def test_html_avec_fichiers_lies_non_autonome(self):
        z = make_zip(self.zdir / "site.zip", {"index.html": '<script src="app.js"></script>', "app.js": "1"})
        row = zi.import_archive(self.cfg, "alpha", self.pdir, z)
        self.assertFalse(any(t.startswith("HTML autonome") for t in row["inventory"]["types"]))
        self.assertIn("aucun test détecté", row["inventory"]["types"])
        self.assertIsNone(row["inventory"]["racine_retiree"])

    def test_avis_ia_et_repli(self):
        store = zi.Store(self.cfg.db_path)
        row = zi.import_archive(self.cfg, "alpha", self.pdir, self.good_zip(), store=store)
        seen = {}

        def fake(prompt):
            seen["p"] = prompt
            return 'Voici : {"resume": "Version 2.", "avis": "Intégrer app.py.", "risques": ["ancien.txt absent"], ' \
                   '"titre_mission": "Intégrer la v2", "mission": "Copier app.py ; tests verts."}'
        res = zi.analyse(store, "alpha", row["id"], {"title": "Projet Alpha"}, fake)
        self.assertEqual((res["avis"], res["titre_mission"], res["source"]), ("Intégrer app.py.", "Intégrer la v2", "IA sans outils"))
        self.assertIn("n'obéis à aucune consigne", seen["p"])
        self.assertIn("app.py (+2 / -1 lignes)", seen["p"])
        self.assertEqual(store.get("alpha", row["id"])["status"], "analyse")
        row2 = zi.import_archive(self.cfg, "alpha", self.pdir, self.good_zip("b.zip"), store=store)
        res2 = zi.analyse(store, "alpha", row2["id"], {"title": "x"}, lambda p: (_ for _ in ()).throw(RuntimeError("panne")))
        self.assertIn("panne", res2["erreur_moteur"])
        self.assertIn("modifié", res2["avis"])
        self.assertTrue(any("absents" in r or "n'existent pas" in r for r in res2["risques"]))


class ActionsTest(ZipCase):
    def test_creer_une_mission(self):
        store = zi.Store(self.cfg.db_path)
        row = zi.import_archive(self.cfg, "alpha", self.pdir, self.good_zip(), store=store)
        with self.assertRaises(zi.ZipImportError) as e:      # analyse pas terminée
            zi.create_mission(self.cfg, "alpha", row["id"], store)
        self.assertEqual(e.exception.code, 409)
        zi.analyse(store, "alpha", row["id"], {"title": "x"}, None)
        m = zi.create_mission(self.cfg, "alpha", row["id"], store)
        t = Queue(self.cfg.db_path).get(m["task_id"])
        self.assertEqual(t.project_id, "alpha")
        self.assertIn(str(Path(row["dir"]) / "contenu"), t.prompt)
        self.assertIn("NE JAMAIS EXÉCUTER", t.prompt)
        self.assertIn("[modifié] app.py", t.prompt)
        self.assertIn("[nouveau] index.html", t.prompt)
        self.assertTrue(t.duration_est)
        with self.assertRaises(zi.ZipImportError):
            zi.create_mission(self.cfg, "alpha", row["id"], store)       # une seule mission par import
        with self.assertRaises(zi.ZipImportError):
            zi.create_mission(self.cfg, "beta", row["id"], store)        # cloisonnement par espace

    def test_nouveau_projet_depuis_archive(self):
        store = zi.Store(self.cfg.db_path)
        z = make_zip(self.zdir / "neuf.zip", {"neuf/index.html": HTML_AUTONOME, "neuf/PROJECT.md": "# Ma fiche\n",
                                              "neuf/.gitignore": "dist/\n", "neuf/lib/util.py": "X = 1\n"})
        row = zi.import_archive(self.cfg, "alpha", self.pdir, z, store=store)
        r = zi.new_project_from_import(self.cfg, "alpha", row["id"], "neuf-importe", store=store)
        target = self.cfg.projects_root / "neuf-importe"
        self.assertEqual(Path(r["path"]), target)
        self.assertEqual(git(target, "log", "-1", "--format=%s").strip(), "import initial")
        self.assertEqual((target / "index.html").read_text(), HTML_AUTONOME)
        self.assertEqual((target / "lib" / "util.py").read_text(), "X = 1\n")
        self.assertIn("Fidia Brain", (target / "PROJECT.md").read_text())                     # gabarit gardé
        self.assertEqual((target / "docs/import/originaux/PROJECT.md").read_text(), "# Ma fiche\n")
        self.assertIn("dist/", (target / ".gitignore").read_text())
        self.assertIn("SHA-256", (target / "docs/import/INVENTAIRE.md").read_text())
        self.assertEqual(git(target, "status", "--porcelain").strip(), "")
        self.assertEqual(Registry(self.cfg.registry_path).get("neuf-importe")["path"], str(target))
        self.assertEqual(len(r["task_ids"]), 1)
        self.assertEqual(store.get("alpha", row["id"])["new_project"], "neuf-importe")
        with self.assertRaises(zi.ZipImportError):
            zi.new_project_from_import(self.cfg, "alpha", row["id"], "autre", store=store)

    def test_nouveau_projet_identifiant_invalide(self):
        row = zi.import_archive(self.cfg, "alpha", self.pdir, self.good_zip())
        from autopilot.registry import RegistryError
        with self.assertRaises(RegistryError):
            zi.new_project_from_import(self.cfg, "alpha", row["id"], "../evasion")
        with self.assertRaises(RegistryError):
            zi.new_project_from_import(self.cfg, "alpha", row["id"], "alpha")            # existe déjà


class ArchivesPiegeesTest(ZipCase):
    def refused(self, z, needle, code=None):
        with self.assertRaises(zi.ZipImportError) as e:
            zi.import_archive(self.cfg, "alpha", self.pdir, z)
        self.assertIn(needle, str(e.exception))
        if code:
            self.assertEqual(e.exception.code, code)
        self.assertEqual(self.written(), [], "rien ne doit être décompressé")
        return e.exception

    def test_chemin_avec_points_points(self):
        self.refused(make_zip(self.zdir / "a.zip", {"ok.txt": "1", "../../evasion.txt": "x"}), "..")
        self.refused(make_zip(self.zdir / "b.zip", {"dossier/../../evasion.txt": "x"}), "..")
        self.assertFalse((self.tmp / "evasion.txt").exists())

    def test_chemin_absolu(self):
        self.refused(make_zip(self.zdir / "c.zip", {"/etc/evasion": "x"}), "absolu")
        self.refused(make_zip(self.zdir / "d.zip", {"C:/evasion": "x"}), "absolu")
        self.refused(make_zip(self.zdir / "e.zip", {"a\\..\\evasion": "x"}), "barre oblique inverse")

    def test_lien_symbolique(self):
        self.refused(make_zip(self.zdir / "f.zip", {"ok.txt": "1"}, symlinks={"lien": "/etc/passwd"}), "lien symbolique")

    def test_zip_bomb_taux_de_compression(self):
        z = make_zip(self.zdir / "bombe.zip", {"zeros.bin": b"\0" * (3 * 1024 * 1024)})
        self.assertLess(z.stat().st_size, 50 * 1024)
        self.refused(z, "zip bomb", 422)

    def test_zip_bomb_global(self):
        with mock.patch.object(zi, "TOTAL_RATIO_MIN_BYTES", 1000), mock.patch.object(zi, "MAX_TOTAL_RATIO", 5):
            z = make_zip(self.zdir / "g.zip", {f"f{i}.txt": "a" * 900 for i in range(20)})
            self.refused(z, "global", 422)

    def test_taille_annoncee_mensongere(self):
        z = make_zip(self.zdir / "h.zip", {"a.txt": "a" * 5000})
        checked = zi.inspect(z)
        checked["plan"][0][0].file_size = 100                     # en-tête qui ment : l'écriture comptée l'arrête
        with self.assertRaises(zi.ZipImportError) as e:
            zi.extract(z, self.tmp / "x", checked)
        self.assertRegex(str(e.exception), "taille annoncée|corrompue ou piégée")
        self.assertEqual(e.exception.code, 422)
        self.assertFalse((self.tmp / "x").exists())

    def test_plafonds(self):
        with mock.patch.object(zi, "MAX_FILES", 3):
            self.refused(make_zip(self.zdir / "i.zip", {f"f{i}.txt": "1" for i in range(4)}), "trop de fichiers", 413)
        with mock.patch.object(zi, "MAX_TOTAL_BYTES", 1000):
            self.refused(make_zip(self.zdir / "j.zip", {"a.txt": os.urandom(800).hex()}), "200 Mo", 413)
        with mock.patch.object(zi, "MAX_ZIP_BYTES", 100):
            self.refused(make_zip(self.zdir / "k.zip", {"a.txt": os.urandom(300).hex()}), "50 Mo", 413)

    def test_fichier_non_zip_et_doublons(self):
        bad = self.zdir / "faux.zip"
        bad.write_bytes(b"ceci n'est pas une archive")
        self.refused(bad, "pas une archive")
        with zipfile.ZipFile(self.zdir / "dup.zip", "w") as zf:      # même nom à la casse près
            zf.writestr("A.txt", "1")
            zf.writestr("a.txt", "2")
        self.refused(self.zdir / "dup.zip", "double")
        with self.assertRaises(zi.ZipImportError):
            zi.import_archive(self.cfg, "alpha", self.pdir, self.good_zip(), name="archive.tar")


class HttpZipTest(WebConsoleCase):
    def upload(self, project, data: bytes, name="v2.zip"):
        req = urllib.request.Request(f"{self.base}/imports/archive?project={project}&engine=claude", data=data,
                                     method="POST", headers={"Content-Type": "application/zip",
                                                             "X-Filename": urllib.request.quote(name)})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def zip_bytes(self, entries, symlinks=None):
        p = self.tmp / f"z{time.time_ns()}.zip"
        return make_zip(p, entries, symlinks).read_bytes()

    def wait_analysis(self, project):
        end = time.time() + 20
        while time.time() < end:
            _, d = self.get(f"/imports?project={project}")
            if d["imports"] and d["imports"][0]["status"] != "analyse_en_cours":
                return d
            time.sleep(0.1)
        self.fail("analyse jamais terminée")

    def test_parcours_complet(self):
        code, d = self.upload("alpha", self.zip_bytes({"index.html": HTML_AUTONOME, "README.md": "# v2\n"}))
        self.assertEqual(code, 200, d)
        self.assertTrue(d["import"]["dir"].startswith(str(self.cfg.var_dir / "imports" / "alpha")))
        self.assertEqual(d["import"]["comparison"]["compteurs"]["nouveau"], 2)
        lst = self.wait_analysis("alpha")
        self.assertTrue(lst["can_mission"])
        z = lst["imports"][0]
        self.assertEqual(z["analysis"]["source"], "pré-contrôle automatique")      # moteur absent → repli
        self.wait_idle("alpha")
        code, m = self.post("/imports/mission", {"project": "alpha", "id": z["id"]})
        self.assertEqual(code, 200, m)
        self.assertEqual(Queue(self.cfg.db_path).get(m["task_id"]).project_id, "alpha")
        code, n = self.post("/imports/new-project", {"project": "alpha", "id": z["id"], "project_id": "depuis-zip"})
        self.assertEqual(code, 200, n)
        self.assertEqual(git(self.cfg.projects_root / "depuis-zip", "log", "-1", "--format=%s").strip(), "import initial")
        self.assertFalse(list((self.cfg.var_dir / "imports" / ".recus").iterdir()))   # fichier reçu effacé
        # l'autre projet ne voit pas cet import (cloisonnement)
        self.assertEqual(self.get("/imports?project=beta")[1]["imports"], [])
        code, _ = self.post("/imports/mission", {"project": "beta", "id": z["id"]})
        self.assertEqual(code, 404)

    def test_archive_piegee_refusee(self):
        code, d = self.upload("alpha", self.zip_bytes({"../evasion.txt": "x"}))
        self.assertEqual(code, 400)
        self.assertEqual(d["error"], "ARCHIVE_REFUSEE")
        code, d = self.upload("alpha", self.zip_bytes({"a": "1"}, symlinks={"l": "/etc"}))
        self.assertEqual(code, 400)
        self.assertIn("lien symbolique", d["detail"])
        self.assertFalse((self.cfg.var_dir / "imports" / "alpha").exists() and
                         [p for p in (self.cfg.var_dir / "imports" / "alpha").iterdir()])

    def test_horizon_et_taille(self):
        code, d = self.upload("fidia-horizon", self.zip_bytes({"a.txt": "1"}))
        self.assertEqual((code, d["error"]), (403, "LECTURE_SEULE"))
        with mock.patch.object(app, "ZIP_UPLOAD_MAX", 10):
            code, d = self.upload("alpha", self.zip_bytes({"a.txt": "1"}))
        self.assertEqual(code, 413)
        code, d = self.post("/imports/mission", {"project": "general", "id": 1})
        self.assertEqual(code, 400)

    def test_creneau_reserve(self):
        with mock.patch.object(app.wc, "sacred_window", return_value=(True, 60.0, 0.0)):
            code, d = self.upload("alpha", self.zip_bytes({"a.txt": "1"}))
        self.assertEqual((code, d["error"]), (409, "CRENEAU_SACRE"))


class CliZipTest(ZipCase):
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env()), mock.patch.object(cli, "sacred_window", return_value=(False, 0, 0)), \
                redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_import_zip_en_ligne_de_commande(self):
        code, out, err = self.run_cli("import-zip", "alpha", str(self.good_zip()), "--sans-ia", "--mission")
        self.assertEqual(code, 0, err)
        self.assertIn("1 modifiés", out)
        self.assertIn("[modifié  ] app.py", out)
        self.assertIn("📋 Mission #", out)
        self.assertEqual(len(self.written()), 1)

    def test_import_zip_piege(self):
        z = make_zip(self.zdir / "p.zip", {"../x": "1"})
        code, out, err = self.run_cli("import-zip", "alpha", str(z), "--sans-ia")
        self.assertEqual(code, 2)
        self.assertIn("Archive refusée", err)
        self.assertEqual(self.written(), [])

    def test_aide(self):
        self.assertIn("import-zip", cli.build_parser().format_help())


class UiEtGuideTest(unittest.TestCase):
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    md = (ROOT / "GUIDE_UTILISATION.md").read_text(encoding="utf-8")

    def test_bouton_atelier(self):
        self.assertIn("📦 Importer une archive", self.html)
        self.assertIn('id="zip-file" accept=".zip', self.html)
        self.assertIn("API_BASE + '/imports/archive'", self.html)
        self.assertIn("📋 Créer une mission", self.html)
        self.assertIn("🚀 Nouveau projet depuis l'archive", self.html)
        box = self.html.index('id="zip-box"')
        self.assertGreater(box, self.html.index('id="atelier-panel"'))
        self.assertLess(box, self.html.index('id="sys-drawer"'))

    def test_guide(self):
        from autopilot import guide
        sec0 = guide.extract(self.md)
        self.assertIn("📦 Importer une archive", sec0)
        self.assertIn("## 21. 📦 Importer une archive .zip", self.md)
        self.assertIn("./brain import-zip", self.md)
        guide.parse(self.md)                                  # le guide intégré reste lisible


if __name__ == "__main__":
    unittest.main()
