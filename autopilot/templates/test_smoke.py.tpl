"""Test de démarrage : garantit que la commande de vérification du projet fonctionne dès la création."""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class SmokeTest(unittest.TestCase):
    def test_fichiers_de_pilotage_presents(self):
        for name in ("PROJECT.md", "STATE.md", "AGENTS.md"):
            self.assertTrue((ROOT / name).is_file(), name)

    def test_state_a_une_prochaine_etape(self):
        self.assertIn("Prochaine étape exacte", (ROOT / "STATE.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
