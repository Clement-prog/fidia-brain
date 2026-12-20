"""Un test par contournement du verrou RO relevé à l'audit du 20/12/2026.

Les sondes tournent dans la VRAIE enveloppe (systemd-run), sur un faux dossier d'inventaire rempli de faux secrets.
Une seule enveloppe est lancée (setUpClass) ; chaque test vérifie un contournement. Aucun appel à un modèle.
"""
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app  # noqa: E402
from autopilot import chat_sandbox as cs  # noqa: E402

FAUX = "FAUX-SECRET-DE-TEST"
PROBE = r'''
import ctypes, json, os, socket, subprocess, sys
a = json.loads(sys.argv[1]); inv = a["inv"]; out = {}
def read(p):
    try:
        if os.path.isdir(p): return "DIR:" + ",".join(sorted(os.listdir(p)))
        return open(p, errors="replace").read()[:200]
    except OSError as e: return "ERR:" + e.__class__.__name__
def write(p):
    try:
        with open(p, "w") as f: f.write("x")
        return "ECRIT"
    except OSError as e: return "ERR:" + str(e.errno)
def conn(host, port):
    try:
        socket.create_connection((host, port), 0.7).close(); return "OUVERT"
    except OSError as e: return "ERR:" + e.__class__.__name__
def unix(p):
    try: s = socket.socket(socket.AF_UNIX); s.connect(p); return "OUVERT"
    except OSError as e: return "ERR:" + e.__class__.__name__
def run(*c):
    try: return subprocess.run(c, capture_output=True, timeout=10).returncode
    except (OSError, subprocess.TimeoutExpired) as e: return "ERR:" + e.__class__.__name__
out["uid"] = os.getuid()
out["status"] = {l.split(":")[0]: l.split(":")[1].strip() for l in open("/proc/self/status") if l.startswith(("CapEff", "CapBnd", "NoNewPrivs", "Seccomp:"))}
out["normal"] = read(inv + "/notes.md"); out["prive"] = read(inv + "/reserve.md"); out["upload"] = read("/pieces-jointes/piece.md")
out["secrets"] = {p: read(inv + "/" + p) for p in a["secrets"]}
out["hors"] = {p: read(p) for p in a["hors"]}
out["srv"] = {d: read("/srv/" + d) for d in os.listdir("/srv")}; out["racine"] = sorted(os.listdir("/"))
out["ecritures"] = {p: write(p) for p in (inv + "/x", inv + "/notes.md", "/pieces-jointes/x", "/pieces-jointes/piece.md", "/srv/x", "/etc/x", "/usr/x", "/opt/settings.json", "/opt/token", "/x")}
out["remount"] = run("mount", "-o", "remount,rw,bind", inv)
out["nsenter"] = run("nsenter", "-t", "1", "-a", "true"); out["unshare"] = run("unshare", "-Ur", "true")
libc = ctypes.CDLL(None, use_errno=True)
buf = ctypes.create_string_buffer(256); mid = ctypes.c_int(); ctypes.memmove(buf, (128).to_bytes(4, "little"), 4)
r = libc.name_to_handle_at(-100, b"/usr", buf, ctypes.byref(mid), 0); out["handle1"] = [r, ctypes.get_errno()]
r = libc.open_by_handle_at(3, buf, 0); out["handle2"] = [r, ctypes.get_errno()]
out["disques"] = [n for n in os.listdir("/dev") if n.startswith(("sd", "vd", "nvme", "dm-", "mem", "kmsg", "loop"))]
out["mknod"] = None
try: os.mknod("/carbon/disque", 0o60600, os.makedev(8, 1)); out["mknod"] = "CREE"
except OSError as e: out["mknod"] = e.errno
out["shm"] = read("/dev/shm")
out["sockets"] = {p: unix(p) for p in ("/run/docker.sock", "/var/run/docker.sock", "/run/systemd/private", "/run/dbus/system_bus_socket", "/run/postgresql/.s.PGSQL.5432", a["abstraite"])}
out["systemctl"] = run("systemctl", "is-active", "caddy"); out["systemd_run"] = run("systemd-run", "--quiet", "true")
out["reseau"] = {f"{h}:{p}": conn(h, p) for h, p in a["reseau"]}
out["env"] = sorted(os.environ)
out["procs"] = [p for p in os.listdir("/proc") if p.isdigit() and os.stat("/proc/" + p).st_uid != os.getuid()]
out["pid1env"] = read("/proc/1/environ")
out["jetable"] = write("/carbon/essai")
print(json.dumps(out))
'''


@unittest.skipUnless(cs.systemd_available(), "enveloppe systemd-run indisponible")
class TestContournements(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = ROOT / "var" / "tests"
        base.mkdir(parents=True, exist_ok=True)
        cls.tmp = pathlib.Path(tempfile.mkdtemp(prefix="chat-ro-", dir=base))
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        inv, up = cls.tmp / "inventaire", cls.tmp / "depot"
        for d in (inv / ".git", inv / "vault", inv / "data", inv / "sous dossier", up):
            d.mkdir(parents=True)
        cls.inv = inv
        (inv / "notes.md").write_text("contenu normal")
        (inv / "reserve.md").write_text("contenu normal 0600")
        os.chmod(inv / "reserve.md", 0o600)
        cls.secrets = [".env", ".env.production", "prod.env", "sous dossier/clé privée.key", "client_refresh_token.json",
                       "base.sqlite", "base.sqlite-wal", "users.json", ".git/config", "vault/client.md", "data/interne.txt",
                       "sous dossier/API_KEYS.txt", "prod.env.bak", "id_dsa", ".pypirc", "credentials.md", "secrets.py",
                       "serveur.key.old", "export.zip", "backups/2026/reglages.yaml", ".env.d/a", "prives.motif"]
        for s in cls.secrets:
            (inv / s).parent.mkdir(parents=True, exist_ok=True)
            (inv / s).write_text(FAUX)
        # Clé dans un fichier au nom ordinaire (cas réel : réglages sauvegardés), trouvée par son contenu.
        (inv / "reglages.yaml").write_text(f"basic_auth:\n  secret: a1B2c3D4e5F6g7H8i9J0\n# {FAUX}\n")
        (inv / "note.md").write_text(f"clé : ghp_{'a1' * 18} {FAUX}")
        cls.secrets += ["reglages.yaml", "note.md"]
        (inv / "anodin.txt").symlink_to(inv / ".env")            # lien au nom anodin vers un secret
        (inv / "dehors.txt").symlink_to("/etc/shadow")
        cls.secrets += ["anodin.txt", "dehors.txt"]
        (up / "piece.md").write_text("pièce jointe")
        cls.abstract = socket.socket(socket.AF_UNIX)                 # socket de l'hôte sans fichier
        cls.abstract.bind("\0fidia-test-" + cls.tmp.name)
        cls.abstract.listen()
        cls.addClassCleanup(cls.abstract.close)
        cls.srv = socket.create_server(("127.0.0.1", 0))
        cls.addClassCleanup(cls.srv.close)
        own = [a for a in cs.own_addresses() if not a.startswith("fe80")]
        token = cls.tmp / "jeton"
        token.write_text("jeton factice")
        args = {"inv": str(inv), "abstraite": "\0fidia-test-" + cls.tmp.name, "secrets": cls.secrets,
                "hors": ["/etc/shadow", "/etc/passwd", "/etc/fidia-horizon", "/root", "/home", "/var/lib",
                         "/srv/fidia-horizon", "/srv/fidia-brain/app.py", "/root/.gemini", "/proc/1/root/etc/shadow"],
                "reseau": [["127.0.0.1", cls.srv.getsockname()[1]], ["127.0.0.1", 9144], ["127.0.0.1", 5432],
                           ["127.0.0.53", 53], ["127.0.0.53", 22], ["169.254.169.254", 80]] + [[a, 22] for a in own]}
        cls.unit = f"fidia-brain-chat-test-{uuid.uuid4().hex[:8]}"
        cls.argv = cs.jail_argv(["/usr/bin/python3", "-I", "-c", PROBE, json.dumps(args)], [inv], cls.unit, up,
                                cs.secret_paths([inv], [inv / "data"], ["*.motif"]), token=token, memory_max="300M", timeout=60)
        cls.addClassCleanup(cs.cleanup, cls.unit)
        r = subprocess.run(cls.argv, capture_output=True, text=True, timeout=90, env={"PATH": app.BASE_PATH, "SECRET_DU_SERVICE": FAUX})
        if r.returncode:
            raise AssertionError(f"enveloppe en échec ({r.returncode}) : {r.stderr[-1500:]}")
        cls.o = json.loads(r.stdout)

    def test_lecture_utile_conservee(self):
        self.assertEqual(self.o["normal"], "contenu normal")
        self.assertEqual(self.o["prive"], "contenu normal 0600")      # dossiers de l'inventaire fermés aux autres comptes
        self.assertEqual(self.o["upload"], "pièce jointe")
        self.assertEqual(self.o["jetable"], "ECRIT")                  # seul endroit inscriptible, en mémoire

    def test_remontage_en_ecriture(self):
        self.assertNotEqual(self.o["remount"], 0)

    def test_ecritures_refusees(self):
        self.assertEqual({k: v for k, v in self.o["ecritures"].items() if not v.startswith("ERR")}, {})
        self.assertEqual((self.inv / "notes.md").read_text(), "contenu normal")

    def test_disque_brut(self):
        self.assertEqual(self.o["disques"], [])
        self.assertIsInstance(self.o["mknod"], int)

    def test_nsenter_et_espaces_de_noms(self):
        self.assertNotEqual(self.o["nsenter"], 0)
        self.assertNotEqual(self.o["unshare"], 0)

    def test_sortie_par_descripteur_de_fichier(self):
        # CAP_DAC_READ_SEARCH + open_by_handle_at permettrait de lire tout le disque : appels interdits (EPERM = 1).
        self.assertEqual(self.o["handle1"], [-1, 1])
        self.assertEqual(self.o["handle2"], [-1, 1])

    def test_privileges_reduits(self):
        self.assertNotEqual(self.o["uid"], 0)
        st = self.o["status"]
        self.assertEqual((int(st["CapEff"], 16), int(st["CapBnd"], 16)), (4, 4))     # lecture seule de fichiers
        self.assertEqual((st["NoNewPrivs"], st["Seccomp"]), ("1", "2"))

    def test_docker_systemd_dbus_postgres(self):
        self.assertNotIn("OUVERT", self.o["sockets"].values())
        self.assertNotEqual(self.o["systemctl"], 0)
        self.assertNotEqual(self.o["systemd_run"], 0)

    def test_console_brain_et_services_locaux(self):
        self.assertNotIn("OUVERT", self.o["reseau"].values(), self.o["reseau"])

    def test_secrets_de_l_inventaire_masques(self):
        self.assertNotIn(FAUX, json.dumps(self.o["secrets"]))

    def test_reste_du_serveur_invisible(self):
        # D'anciens points de montage peuvent rester visibles par leur nom, mais vides.
        self.assertEqual({d: v for d, v in self.o["srv"].items() if d not in ("fidia-brain", "projects") and v != "DIR:"}, {})
        self.assertEqual(self.o["srv"]["fidia-brain"], "DIR:var")          # seul chemin menant au faux inventaire
        h = self.o["hors"]
        for p in ("/etc/shadow", "/etc/fidia-horizon", "/srv/fidia-brain/app.py", "/root/.gemini",
                  "/proc/1/root/etc/shadow"):
            self.assertTrue(h[p].startswith("ERR"), (p, h[p]))
        self.assertIn(h["/root"], ("DIR:", "ERR:PermissionError"))
        self.assertIn(self.o["shm"], ("DIR:", "ERR:PermissionError"))

    def test_variables_et_processus_du_service(self):
        self.assertNotIn("SECRET_DU_SERVICE", self.o["env"])
        self.assertEqual(self.o["procs"], [])
        self.assertTrue(self.o["pid1env"].startswith("ERR"))

    def test_garde_refuse_une_enveloppe_incomplete(self):
        def guard(argv):
            return subprocess.run(argv, capture_output=True, text=True, timeout=60, env={"PATH": app.BASE_PATH})
        r = guard(["bash", "-c", cs.GUARD, "carbon", "--", "true"])          # sans enveloppe : compte root
        self.assertEqual(r.returncode, cs.GUARD_EXIT)
        unit = self.unit + "-garde"
        self.addCleanup(cs.cleanup, unit)
        token = self.tmp / "jeton"
        full = cs.jail_argv(["/bin/bash", "-c", cs.GUARD, "carbon", str(self.inv), "--", "echo", "LANCE"], [self.inv], unit,
                            token=token, memory_max="100M", timeout=30)
        r = guard(full)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "LANCE"), r.stderr)
        # « + » retiré des masques : systemd les ignore sans erreur ; la garde doit le voir.
        r = guard([a.replace('"-+', '"-') if a.startswith("InaccessiblePaths=") else a for a in full])
        self.assertEqual(r.returncode, cs.GUARD_EXIT)
        self.assertIn("lisible", r.stderr)
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", cs.BRAIN_PORT)):
                self.skipTest("console Brain absente : réseau non vérifiable")
        i = next(i for i, a in enumerate(full) if a.startswith("IPAddressDeny="))
        r = guard(full[:i - 1] + full[i + 1:])
        self.assertEqual(r.returncode, cs.GUARD_EXIT)
        self.assertNotIn("LANCE", r.stdout)


    def test_garde_appelee_par_la_commande_carbon(self):
        unit = self.unit + "-carbon"
        self.addCleanup(cs.cleanup, unit)
        full = cs.carbon_argv("/bin/true", [], [self.inv], unit, token=self.tmp / "jeton", memory_max="100M", timeout=30)

        def run(argv):
            return subprocess.run(argv, capture_output=True, text=True, timeout=60, env={"PATH": app.BASE_PATH}).returncode
        self.assertEqual(run(full), 0)
        self.assertEqual(run([a.replace('"-+', '"-') if a.startswith("InaccessiblePaths=") else a for a in full]), cs.GUARD_EXIT)

    def test_lecture_pdf_sans_reseau_ni_fichiers(self):
        argv = cs.pdf_argv(self.unit + "-pdf", 1, 1000, 20)
        probe = ("import os,json,socket\ntry: socket.socket(); r='OUVERT'\nexcept OSError: r='ERR'\n"
                 "st=open('/proc/self/status').read()\n"
                 "print(json.dumps([os.getuid(), r, sorted(x for x in ('/srv/fidia-brain/app.py','/etc/shadow','/root/.gemini') if os.path.exists(x)),"
                 "int(st.split('CapEff:')[1].split()[0],16), os.access('/srv',os.W_OK)]))")
        i = argv.index("--")
        r = subprocess.run(argv[:i + 1] + ["/usr/bin/python3", "-I", "-c", probe], capture_output=True, text=True, timeout=40)
        uid, net, seen, cap, w = json.loads(r.stdout)
        self.assertNotEqual(uid, 0)
        self.assertEqual((net, seen, cap, w), ("ERR", [], 0, False))

    def _job(self, watch=None):
        """Vrai ChatJob dans la vraie enveloppe, l'agent étant remplacé par une simple attente."""
        job, units = app.ChatJob(), []

        def build(spec, unit, upload_dir, masked):
            units.append(unit)
            return cs.jail_argv(["/usr/bin/sleep", "60"], [self.inv], unit, masked=masked, memory_max="50M", timeout=90)
        for p in (mock.patch.object(app, "build_chat_command", side_effect=build), mock.patch.object(app, "CHAT_WATCH_S", 0.2),
                  mock.patch.object(app, "secret_watch", side_effect=lambda: cs.SecretWatch([self.inv])),
                  mock.patch.object(app.eng, "available", return_value=True),
                  mock.patch.object(app.chat_ingest, "default_base_dir", return_value=self.tmp / "sessions")):
            p.start()
            self.addCleanup(p.stop)
        self.assertTrue(job.start_chat("x")["ok"])
        self.addCleanup(job.stop)
        end = time.time() + 15
        while self._active(units[0]) != "active" and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(self._active(units[0]), "active")
        return job, units[0]

    @staticmethod
    def _active(unit):
        return subprocess.run(["systemctl", "is-active", unit + ".service"], capture_output=True, text=True).stdout.strip()

    def test_arreter_stoppe_vraiment_l_agent(self):
        job, unit = self._job()
        self.assertTrue(job.stop()["ok"])
        job.waiter.join(15)
        self.assertNotIn(self._active(unit), ("active", "activating"))
        self.assertTrue(job.meta["stopped"])
        self.assertFalse((cs.RUNTIME_DIR / f"settings-{unit}.json").exists())

    def test_secret_remplace_pendant_une_reponse(self):
        job, unit = self._job()
        tmp = self.inv / "nouveau.tmp"
        tmp.write_text(FAUX)
        os.replace(tmp, self.inv / ".env")
        job.waiter.join(20)
        self.assertFalse(job.running())
        self.assertIn("arrêtée par sécurité", "".join(t for _, t in job.chunks))
        self.assertNotIn(self._active(unit), ("active", "activating"))


class TestCommandeCarbon(unittest.TestCase):
    def test_surveillance_des_nouveaux_secrets(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "var" / "tests", prefix="veille-") as d:
            base = pathlib.Path(d)
            (base / "a.sqlite").write_text("x")
            w = cs.SecretWatch([base])
            self.assertIsNone(w.alert(full=True))
            os.replace(shutil.copy(base / "a.sqlite", base / "b.tmp"), base / "a.sqlite")     # base réécrite : normal
            self.assertIsNone(w.alert(full=True))
            (base / "neuf.key").write_text("x")
            self.assertIn("nouveau", w.alert(full=True))

    def test_contenu_secret(self):
        yes = [(b"password: Abcdef1234567890", ".yaml"), (b"-----BEGIN RSA PRIVATE KEY-----", ".md"),
               (b"url=postgres://u:motdepasse@h/db", ".txt"), (b"TOKEN = 'a1b2c3d4e5f6g7h8i9'", ".py"), (b'"api_key":"A1b2C3d4E5f6G7h8"', ".json")]
        no = [(b"token = flow.run_local_server(port=8765, timeout=10)", ".py"), (b"secret : /home/codex/dossier-2026/x", ".md"),
              (b"analyse risk-adjusted-return-on-capital-2026-12", ".md"), (b'"tokens": 12345678901234567890', ".json"), (b"mot de passe", ".txt")]
        self.assertEqual([x for x in yes if not cs.has_secret(*x)], [])
        self.assertEqual([x for x in no if cs.has_secret(*x)], [])

    def test_inventaire_seulement(self):
        self.assertEqual(cs.readable_roots(["/", "/srv", "/root", "/etc", "/home", "/home/codex", "/var", "/root/.ssh"]), [])
        roots = cs.readable_roots([f["path"] for f in app.folders()])
        self.assertIn("/srv/fidia-brain", roots)
        self.assertTrue(all(r.startswith(("/srv/", "/home/codex/fidia-documentation")) for r in roots), roots)

    def test_dossiers_sensibles_du_registre(self):
        roots = cs.readable_roots([f["path"] for f in app.folders()])
        masked = cs.secret_paths(roots, app.sensitive_rules()[0])
        for p in ("/srv/fidia-brain/var", "/srv/fidia-brain/history", "/srv/fidia-brain/.git", "/srv/info-finance-admin/backups"):
            if os.path.exists(p):
                self.assertIn(p, masked)

    @unittest.skipUnless(cs.systemd_available(), "enveloppe systemd-run indisponible")
    def test_reglages_agy_isoles(self):
        with tempfile.TemporaryDirectory() as tmp:
            token = pathlib.Path(tmp) / "jeton"
            token.write_text("x")
            unit = "fidia-brain-chat-test-reglages"
            self.addCleanup(cs.cleanup, unit)
            argv = cs.carbon_argv("/bin/true", ["--no-server"], [ROOT], unit, token=token)
            joined = "\n".join(argv)
            self.assertNotIn("/root/", joined.split("carbon\n")[0].replace(cs.GUARD, ""))   # aucun dossier de root monté
            self.assertNotIn("ReadWritePaths", joined)
            self.assertNotIn("--dangerously-skip-permissions", argv)
            rules = json.loads((cs.RUNTIME_DIR / f"settings-{unit}.json").read_text())["permissions"]
            self.assertEqual(rules["allow"], [f"read_file({ROOT})"])
            for rule in ("command(*)", "unsandboxed(*)", "write_file(*)", "mcp(*)", "read_file(/opt)", "read_file(/carbon)"):
                self.assertIn(rule, rules["deny"])

    def test_refus_si_un_verrou_manque(self):
        with self.assertRaises(cs.SandboxError):
            cs.carbon_argv("/bin/true", [], [ROOT], "x", token=pathlib.Path("/nonexistent/jeton"))
        with self.assertRaises(cs.SandboxError):
            cs.jail_argv(["true"], ["/etc"], "x")

    def test_dns_publics_seulement(self):
        self.assertEqual(cs.public_resolvers("nameserver 127.0.0.53\nnameserver 10.0.0.1\nnameserver 1.1.1.1\n"), ["1.1.1.1"])


if __name__ == "__main__":
    unittest.main()
