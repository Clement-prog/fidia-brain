"""Tests du chat flottant Carbon (RO), ingestion multi-fichiers + ZIP et prompt-architect."""
import io
import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app  # noqa: E402
from autopilot import chat_ingest as ci  # noqa: E402
from autopilot import chat_sandbox as cs  # noqa: E402


def _make_zip(entries: list[tuple[str, bytes, int | None]]) -> bytes:
    """Construit un ZIP en mémoire. Le 3e champ optionnel est external_attr (ex. lien symbolique)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content, ext_attr in entries:
            zi = zipfile.ZipInfo(name)
            zi.compress_type = zipfile.ZIP_DEFLATED
            if ext_attr is not None:
                zi.external_attr = ext_attr
            zf.writestr(zi, content)
    return buf.getvalue()


def _make_docx(paragraphs: list[str]) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    return _make_zip([("word/document.xml", xml.encode("utf-8"), None)])


def _make_png() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (12, 8), color=(255, 133, 0)).save(buf, format="PNG")
    return buf.getvalue()


class TestIngest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self.tmp.name)
        self.sid = ci.new_session_id()

    def tearDown(self):
        self.tmp.cleanup()

    def test_text_docx_image_and_context(self):
        ci.ingest_bytes(self.base, self.sid, "note.md", b"# Titre\nBonjour Cl\xc3\xa9ment\n")
        ci.ingest_bytes(self.base, self.sid, "data.json", b'{"a": 1, "b": 2}')
        ci.ingest_bytes(self.base, self.sid, "tab.csv", b"col1,col2\n1,2\n")
        ci.ingest_bytes(self.base, self.sid, "rapport.docx", _make_docx(["Paragraphe un", "Paragraphe deux"]))
        ci.ingest_bytes(self.base, self.sid, "apercu.png", _make_png())
        m = ci.load_manifest(self.base, self.sid)
        by_name = {f["nom"]: f for f in m["files"]}
        self.assertEqual(by_name["note.md"]["statut"], "lu")
        self.assertIn("Paragraphe deux", by_name["rapport.docx"]["extrait"])
        self.assertEqual(by_name["apercu.png"]["statut"], "meta")
        self.assertIn("12x8", by_name["apercu.png"]["info"])
        ctx = ci.build_context(self.base, self.sid)
        self.assertIn("PIÈCES JOINTES", ctx)
        self.assertIn("read_file", ctx)
        self.assertIn("rapport.docx", ctx)

    def test_pdf_extraction(self):
        # PDF minimal valide avec une ligne de texte
        pdf_bytes = (
            b"%PDF-1.4\n1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n"
            b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n"
            b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>endobj\n"
            b"4 0 obj<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>endobj\n"
            b"5 0 obj<< /Length 44 >>stream\nBT /F1 12 Tf 10 50 Td (Hello Fidia PDF) Tj ET\nendstream\nendobj\n"
            b"trailer<< /Root 1 0 R >>\n%%EOF\n"
        )
        res = ci.ingest_bytes(self.base, self.sid, "doc.pdf", pdf_bytes)
        entry = res["added"][0]
        if not cs.systemd_available():
            self.assertEqual(entry["statut"], "non_lu")       # jamais lu hors enveloppe
            return
        self.assertEqual(entry["statut"], "lu", entry["info"])
        self.assertIn("Hello Fidia PDF", entry["extrait"])
        self.assertIn("1 p.", entry["info"])
        bad = ci.ingest_bytes(self.base, self.sid, "casse.pdf", b"%PDF-1.4 rien")["added"][0]
        self.assertEqual(bad["statut"], "erreur")

    def test_zip_valid_non_executable_and_raw_removed(self):
        raw_zip = _make_zip([
            ("proj/readme.md", b"# Archive\nContenu test", None),
            ("proj/script.sh", b"#!/bin/sh\necho hi", 0o100755 << 16),
        ])
        res = ci.ingest_bytes(self.base, self.sid, "bundle.zip", raw_zip)
        self.assertEqual(len(res["added"]), 2)
        sdir = ci.session_dir(self.base, self.sid)
        self.assertEqual(list(sdir.glob("tmp_*.zip")), [])  # archive brute supprimée après extraction
        for entry in res["added"]:
            mode = os.stat(entry["chemin"]).st_mode
            self.assertEqual(mode & 0o111, 0, entry["nom"])  # jamais exécutable

    def test_zip_security_guards(self):
        # zip-slip ..
        with self.assertRaises(ci.IngestError):
            ci.ingest_bytes(self.base, self.sid, "slip.zip", _make_zip([("../evil.txt", b"bad", None)]))
        # chemin absolu
        with self.assertRaises(ci.IngestError):
            ci.ingest_bytes(self.base, self.sid, "abs.zip", _make_zip([("/etc/passwd", b"bad", None)]))
        # lien symbolique
        with self.assertRaises(ci.IngestError):
            ci.ingest_bytes(self.base, self.sid, "lnk.zip",
                            _make_zip([("link", b"/etc/passwd", (stat.S_IFLNK | 0o777) << 16)]))
        # zip bomb (taux > 100:1 sur > 1 Mo)
        with self.assertRaises(ci.IngestError) as cm:
            ci.ingest_bytes(self.base, self.sid, "bomb.zip", _make_zip([("big.txt", b"A" * (2 * 1024 * 1024), None)]))
        self.assertEqual(cm.exception.code, 422)
        # trop de fichiers (> 200)
        many = [(f"f{i}.txt", b"ok", None) for i in range(ci.MAX_ZIP_FILES + 5)]
        with self.assertRaises(ci.IngestError) as cm:
            ci.ingest_bytes(self.base, self.sid, "many.zip", _make_zip(many))
        self.assertEqual(cm.exception.code, 413)

    def test_extension_size_and_session_validation(self):
        with self.assertRaises(ci.IngestError) as cm:
            ci.ingest_bytes(self.base, self.sid, "evil.exe", b"MZ")
        self.assertEqual(cm.exception.code, 415)
        with self.assertRaises(ci.IngestError) as cm:
            ci.ingest_bytes(self.base, self.sid, "huge.txt", b"x" * (ci.MAX_UPLOAD_BYTES + 1))
        self.assertEqual(cm.exception.code, 413)
        with self.assertRaises(ci.IngestError):
            ci.valid_session_id("../etc")
        with self.assertRaises(ci.IngestError):
            ci.valid_session_id("short")

    def test_purge_expired(self):
        old_sid = ci.new_session_id()
        ci.ingest_bytes(self.base, self.sid, "fresh.txt", b"ok")
        ci.ingest_bytes(self.base, old_sid, "old.txt", b"old")
        old_dir = ci.session_dir(self.base, old_sid)
        old_ts = time.time() - ci.SESSION_TTL_S - 60
        os.utime(ci.manifest_path(old_dir), (old_ts, old_ts))
        os.utime(old_dir, (old_ts, old_ts))
        removed = ci.purge_expired(self.base)
        self.assertEqual(removed, 1)
        self.assertFalse(old_dir.exists())
        self.assertTrue(ci.session_dir(self.base, self.sid).exists())

    # ---- défauts relevés à l'audit du 20/12/2026
    def _disk(self):
        return sorted(p.name for p in ci.session_dir(self.base, self.sid).rglob("*") if p.is_file() and p.name != ci.MANIFEST)

    def test_docx_chiffre_ou_compression_inconnue(self):
        good = _make_docx(["x"])
        enc = bytearray(good)
        for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            enc[enc.index(sig) + off] |= 1                    # drapeau « chiffré »
        odd = bytearray(good)
        for sig, off in ((b"PK\x03\x04", 8), (b"PK\x01\x02", 10)):
            odd[odd.index(sig) + off] = 97                    # méthode de compression inexistante
        for name, raw in (("chiffre.docx", enc), ("inconnu.docx", odd)):
            e = ci.ingest_bytes(self.base, self.sid, name, bytes(raw))["added"][0]
            self.assertEqual(e["statut"], "erreur", name)
        self.assertEqual(len(self._disk()), ci.load_manifest(self.base, self.sid)["files"].__len__())
        with self.assertRaises(ci.IngestError):
            ci.ingest_bytes(self.base, self.sid, "inconnu.zip", bytes(odd))
        self.assertEqual(len(self._disk()), 2)                # l'archive refusée ne laisse rien

    def test_docx_avec_entites_refuse(self):
        bomb = b'<!DOCTYPE d [<!ENTITY a "aaaa">]><d>&a;</d>'
        e = ci.ingest_bytes(self.base, self.sid, "b.docx", _make_zip([("word/document.xml", bomb, None)]))["added"][0]
        self.assertEqual(e["statut"], "erreur")

    def test_docx_utf16_ou_imbrique(self):
        utf16 = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE d [<!ENTITY a "aaaa">]><d>&a;</d>'.encode("utf-16")
        ns = b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        nested = ns + b"<w:p>" * 200_000 + b"</w:p>" * 200_000 + b"</w:document>"
        for name, xml in (("u.docx", utf16), ("n.docx", nested)):
            path = self.base / name
            path.write_bytes(_make_zip([("word/document.xml", xml, None)]))
            t = time.time()
            self.assertEqual(ci.inspect_file(path)[0], "erreur", name)
            self.assertLess(time.time() - t, 2)

    def test_pdf_lu_seulement_dans_l_enveloppe(self):
        with mock.patch.object(cs, "systemd_available", return_value=True), \
                mock.patch.object(ci.subprocess, "run", side_effect=OSError) as run:
            ci.ingest_bytes(self.base, self.sid, "a.pdf", b"%PDF-1.4")
        self.assertEqual([c.args[0][0] for c in run.call_args_list], ["systemd-run"])

    def test_liste_des_pieces_bornee(self):
        files = [(f"{i:03d}" + "n" * 150 + "/" + "m" * 150 + ".txt", b"", None) for i in range(200)]
        ci.ingest_bytes(self.base, self.sid, "a.zip", _make_zip(files))
        ctx = ci.build_context(self.base, self.sid)
        self.assertLess(len(ctx), ci.MAX_LIST_CHARS + ci.MAX_CONTEXT_CHARS + 2000)
        self.assertIn("non listé", ctx)

    def test_nom_trop_long(self):
        e = ci.ingest_bytes(self.base, self.sid, "n" * 400 + ".txt", b"ok")["added"][0]
        self.assertLess(len(e["nom"]), 100)
        for raw in ("a." + "x" * 400, "\x00"):
            with self.assertRaises(ci.IngestError):
                ci.ingest_bytes(self.base, self.sid, raw, b"ok")
        with self.assertRaises(ci.IngestError) as cm:
            ci.ingest_bytes(self.base, self.sid, "long.zip", _make_zip([("d/" + "n" * 300 + ".txt", b"ok", None)]))
        self.assertEqual(cm.exception.code, 422)
        self.assertEqual(len(self._disk()), 1)

    def test_echec_ne_laisse_rien(self):
        with mock.patch.object(ci, "_save_manifest", side_effect=OSError("disque plein")):
            for name, raw in (("a.txt", b"ok"), ("a.zip", _make_zip([("f.txt", b"ok", None)]))):
                with self.assertRaises(ci.IngestError):
                    ci.ingest_bytes(self.base, self.sid, name, raw)
        self.assertEqual(self._disk(), [])

    def test_envois_simultanes_et_plafonds(self):
        errors = []

        def send(i):
            try:
                ci.ingest_bytes(self.base, self.sid, f"f{i}.txt", b"x" * 1000)
            except ci.IngestError as exc:
                errors.append(exc.code)
        with mock.patch.object(ci, "MAX_SESSION_BYTES", 12_000):
            ts = [threading.Thread(target=send, args=(i,)) for i in range(20)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        files = ci.load_manifest(self.base, self.sid)["files"]
        self.assertEqual((len(files), len(self._disk()), errors), (12, 12, [413] * 8))

    def test_plafond_global_et_manifeste_efface(self):
        ci.ingest_bytes(self.base, self.sid, "a.txt", b"x" * 1000)
        ci.manifest_path(ci.session_dir(self.base, self.sid)).unlink()        # le plafond vient du disque
        with mock.patch.object(ci, "MAX_SESSION_BYTES", 1500), self.assertRaises(ci.IngestError):
            ci.ingest_bytes(self.base, self.sid, "b.txt", b"x" * 1000)
        with mock.patch.object(ci, "MAX_GLOBAL_BYTES", 1500), self.assertRaises(ci.IngestError) as cm:
            ci.ingest_bytes(self.base, ci.new_session_id(), "b.txt", b"x" * 1000)
        self.assertEqual(cm.exception.code, 507)

    def test_manifeste_non_ecrasable(self):
        for name in ("manifeste.json", "MANIFESTE.JSON"):
            ci.ingest_bytes(self.base, self.sid, name, b'{"files": []}')
        names = [f["nom"] for f in ci.load_manifest(self.base, self.sid)["files"]]
        self.assertEqual(len(names), 2)
        self.assertNotIn("manifeste.json", [n.lower() for n in names])

    def test_purge_respecte_l_activite(self):
        ci.ingest_bytes(self.base, self.sid, "a.txt", b"ok")
        d, old = ci.session_dir(self.base, self.sid), time.time() - ci.SESSION_TTL_S - 60

        def age():
            for p in (ci.manifest_path(d), d):
                os.utime(p, (old, old))
        age()
        self.assertEqual(ci.purge_expired(self.base, keep={self.sid}), 0)     # réponse en cours
        ci.touch_session(self.base, self.sid)                                  # message envoyé
        self.assertEqual(ci.purge_expired(self.base), 0)
        age()
        self.assertEqual(ci.purge_expired(self.base), 1)

    def test_contexte_sans_chemin_reel(self):
        ci.ingest_bytes(self.base, self.sid, "a.zip", _make_zip([("d/f.txt", b"ok", None), ("g.txt", b"ok", None)]))
        ci.ingest_bytes(self.base, self.sid, "i.png", _make_png())
        ctx = ci.build_context(self.base, self.sid)
        self.assertNotIn(str(self.base), ctx)
        self.assertIn(cs.UPLOAD_MOUNT + "/i.png", ctx)

    def test_parse_multipart(self):
        boundary = "----TestBoundary"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="session_id"\r\n\r\n'
            f"{self.sid}\r\n"
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="files"; filename="a.txt"\r\n'
            "Content-Type: text/plain\r\n\r\n"
            "hello world\r\n"
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        fields, files = ci.parse_multipart(f"multipart/form-data; boundary={boundary}", body)
        self.assertEqual(fields["session_id"], self.sid)
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0][1:], ("a.txt", b"hello world"))


class TestPromptArchitectAndSandbox(unittest.TestCase):
    def test_skill_symlink_and_injection(self):
        link = ROOT / "skills" / "prompt-architect" / "SKILL.md"
        target = ROOT / "skills" / "prompt-architect" / "skill-prompt-architect.md"
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), "skill-prompt-architect.md")
        self.assertEqual(link.resolve(), target.resolve())
        p_off = app.chat_system_prompt(1797780000.0, prompt_architect=False)
        p_on = app.chat_system_prompt(1797780000.0, prompt_architect=True)
        self.assertNotIn("MODE PROMPT ARCHITECT ACTIF", p_off)
        self.assertIn("MODE PROMPT ARCHITECT ACTIF", p_on)
        self.assertIn("Critères de validation (Oui/Non)", p_on)

    def test_chat_refuses_without_systemd_sandbox(self):
        cj = app.ChatJob()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ci, "default_base_dir", return_value=pathlib.Path(tmp)), \
                mock.patch.object(app.cs, "systemd_available", return_value=False):
            res = cj.start_chat("bonjour")
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], 503)
        self.assertFalse(cj.busy())                  # la place est rendue après un échec

    def test_readable_surfaces_denied_actions(self):
        line = json.dumps({"event": "result", "result": {
            "status": "SUCCESS", "response": "", "denied_actions": [{"action": "write_file", "display_name": "Edit"}]
        }})
        out = app.readable(line)
        self.assertEqual(out[0], "err")
        self.assertIn("write_file", out[1])


class TestChatHTTP(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self.tmp.name)
        self.patch = mock.patch.object(ci, "default_base_dir", return_value=self.base)
        self.patch.start()
        self.window = mock.patch.object(app, "sacred_window", return_value=(False, 0, 0))
        self.sacred = self.window.start()
        self.addCleanup(self.window.stop)
        app.CHAT_JOB = app.ChatJob()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/brain/"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        if app.CHAT_JOB.running():
            app.CHAT_JOB.stop()
            time.sleep(0.3)
        self.srv.shutdown()
        self.srv.server_close()
        self.patch.stop()
        self.tmp.cleanup()

    def _post_json(self, path, body, headers=None):
        return self._post(path, json.dumps(body).encode(), {"Content-Type": "application/json", "X-Fidia-Brain": "1", **(headers or {})})

    def _upload(self, files, headers=None, sid=None):
        b = "----BrainTest"
        body = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="files"; filename="{n}"\r\n\r\n'.encode() + d + b"\r\n"
                        for n, d in files)
        if sid:
            body += f'--{b}\r\nContent-Disposition: form-data; name="session_id"\r\n\r\n{sid}\r\n'.encode()
        return self._post("api/chat/upload", body + f"--{b}--\r\n".encode(),
                          {"Content-Type": f"multipart/form-data; boundary={b}", "X-Fidia-Brain": "1", **(headers or {})})

    def _wait_idle(self):
        end = time.time() + 10
        while app.CHAT_JOB.busy() and time.time() < end:
            time.sleep(0.02)
        if app.CHAT_JOB.waiter:
            app.CHAT_JOB.waiter.join(5)

    def _post(self, path, data, headers):
        headers = {k: v for k, v in headers.items() if v is not None}
        req = urllib.request.Request(self.url + path, data=data, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_upload_list_send_reset(self):
        boundary = "----BrainTest"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="files"; filename="memo.md"\r\n'
            "Content-Type: text/markdown\r\n\r\n"
            "# Memo\nTest upload HTTP\r\n"
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        req = urllib.request.Request(
            self.url + "api/chat/upload", data=body, method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "X-Fidia-Brain": "1"},
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertEqual(r.status, 200)
            up = json.loads(r.read())
        self.assertTrue(up["ok"])
        sid = up["session_id"]
        with urllib.request.urlopen(self.url + f"api/chat/files?session_id={sid}", timeout=10) as r:
            fl = json.loads(r.read())
        self.assertEqual(fl["manifest"]["count"], 1)

        # send avec commande simulée (ne lance pas de vrai modèle)
        def fake_start(prompt, session_id=None, prompt_architect=False, follow=True):
            return app.ChatJob.start_chat(app.CHAT_JOB, prompt, session_id=session_id,
                                          prompt_architect=prompt_architect, follow=follow,
                                          command=["echo", "REPONSE_CARBON"])
        with mock.patch.object(app.CHAT_JOB, "start_chat", side_effect=fake_start):
            code, res = self._post_json("api/chat/send", {"prompt": "résume", "session_id": sid, "prompt_architect": True})
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"])
        end = time.time() + 5
        while app.CHAT_JOB.running() and time.time() < end:
            time.sleep(0.05)
        with urllib.request.urlopen(self.url + "api/chat/output?since=0", timeout=10) as r:
            out = json.loads(r.read())
        self.assertIn("REPONSE_CARBON", "".join(c["t"] for c in out["chunks"]))
        self.assertEqual(out["model"], app.CHAT_MODEL)

        code, rst = self._post_json("api/chat/reset", {"session_id": sid})
        self.assertEqual(code, 200)
        self.assertTrue(rst["ok"])
        self.assertFalse(ci.session_dir(self.base, sid).exists())

    # ---- défauts relevés à l'audit du 20/12/2026
    def test_origine_etrangere_refusee(self):
        for h in ({"X-Fidia-Brain": None}, {"Origin": "https://autre.example"}, {"Sec-Fetch-Site": "cross-site"},
                  {"Origin": "null"}, {"Sec-Fetch-Site": "same-site"}):
            self.assertEqual(self._upload([("a.txt", b"x")], h)[0], 403, h)
            for route in ("send", "stop", "reset"):
                self.assertEqual(self._post_json("api/chat/" + route, {"prompt": "x"}, h)[0], 403, (route, h))
        self.assertFalse(any(self.base.iterdir()))
        host = self.url.split("/")[2]
        self.assertEqual(self._upload([("a.txt", b"x")], {"Origin": f"http://{host}", "Sec-Fetch-Site": "same-origin"})[0], 200)

    def test_creneau_protege(self):
        self.sacred.return_value = (True, 60, 0)
        code, res = self._upload([("a.txt", b"x")])
        self.assertEqual((code, res["confirm"]), (423, True))
        self.assertFalse(any(self.base.iterdir()))
        with mock.patch.object(app.CHAT_JOB, "start_chat", return_value={"ok": True}) as start:
            code, res = self._post_json("api/chat/send", {"prompt": "x"})
            self.assertEqual((code, res["confirm"], start.called), (423, True, False))
            self.assertEqual(self._post_json("api/chat/send", {"prompt": "x", "confirm_protected": "true"})[0], 423)
            self.assertEqual(self._post_json("api/chat/send", {"prompt": "x", "confirm_protected": True})[0], 200)
        self.assertEqual(self._upload([("a.txt", b"x")], {"X-Confirm-Protected": "1"})[0], 200)

    def test_purge_automatique_suspendue_la_nuit(self):
        class Stop(BaseException):
            pass
        for night, calls in ((True, 0), (False, 1)):
            self.sacred.return_value = (night, 0, 0)
            with mock.patch.object(ci, "purge_expired") as purge, mock.patch.object(app.time, "sleep", side_effect=Stop):
                with self.assertRaises(Stop):
                    app.chat_purge_loop()
            self.assertEqual(purge.call_count, calls)

    def test_huit_envois_simultanes_un_seul_agent(self):
        real, launched, results = subprocess.Popen, [], []

        def popen(*a, **k):
            launched.append(a)
            return real(*a, **k)
        gate = threading.Barrier(8)

        def send():
            gate.wait()
            results.append(app.CHAT_JOB.start_chat("x", command=["sleep", "1"]))
        with mock.patch.object(app.subprocess, "Popen", side_effect=popen):
            ts = [threading.Thread(target=send) for _ in range(8)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual((len(launched), sum(r["ok"] for r in results)), (1, 1))
        self.assertEqual([r["status"] for r in results if not r["ok"]], [409] * 7)
        self._wait_idle()

    def test_memoire_gardee_en_joignant_un_fichier(self):
        job = app.CHAT_JOB
        sid = job.start_chat("question 1", command=["echo", "reponse 1"])["session_id"]
        self._wait_idle()
        self.assertEqual(self._upload([("a.txt", b"x")], sid=sid)[1]["session_id"], sid)
        self.assertTrue(job.start_chat("question 2", session_id=sid, command=["echo", "reponse 2"])["ok"])
        self._wait_idle()
        self.assertEqual(job.thread, [("question 1", "reponse 1"), ("question 2", "reponse 2")])
        job.start_chat("autre", session_id=ci.new_session_id(), command=["echo", "r"])
        self._wait_idle()
        self.assertEqual(len(job.thread), 1)                                  # autre conversation : mémoire séparée

    def test_nouveau_pendant_une_reponse(self):
        job = app.CHAT_JOB
        job.start_chat("ancien", command=["sh", "-c", "echo debut; sleep 30"])
        self.assertTrue(job.reset()["ok"])
        self.assertFalse(job.busy())
        self.assertEqual((job.thread, job.chunks, job.meta), ([], [], {}))
        job.start_chat("neuf", command=["echo", "ok"])
        self._wait_idle()
        self.assertEqual(job.thread, [("neuf", "ok")])

    def test_arret_pendant_la_preparation(self):
        job, inside, go, res = app.CHAT_JOB, threading.Event(), threading.Event(), []

        def slow(*a, **k):
            inside.set()
            go.wait(5)
            return 0
        with mock.patch.object(ci, "purge_expired", side_effect=slow), mock.patch.object(app.subprocess, "Popen") as popen:
            t = threading.Thread(target=lambda: res.append(job.start_chat("x", command=["true"])))
            t.start()
            inside.wait(5)
            self.assertEqual(job.reset()["status"], 409)
            self.assertTrue(job.stop()["ok"])
            go.set()
            t.join()
            self.assertFalse(popen.called)
        self.assertFalse(res[0]["ok"] or job.busy())

    def test_motif_toujours_renvoye(self):
        code, res = self._upload([("gros.txt", b"x" * (app.MAX_UPLOAD_BODY + 1))])
        self.assertEqual((code, res["ok"]), (413, False))
        code, res = self._upload([("a.zip", _make_zip([("n" * 300 + ".txt", b"x", None)])), ("b.txt", b"ok")])
        self.assertEqual((code, len(res["added"]), len(res["errors"])), (200, 1, 1))
        with mock.patch.object(ci, "ingest_bytes", side_effect=RuntimeError("imprévu")):
            self.assertEqual(self._upload([("a.txt", b"x")])[0], 500)
        self.assertEqual(self._upload([(f"{i}.txt", b"x") for i in range(app.MAX_FILES_PER_REQUEST + 1)])[0], 413)

    def test_send_empty_rejected(self):
        code, res = self._post_json("api/chat/send", {"prompt": "   "})
        self.assertEqual(code, 400)
        self.assertFalse(res["ok"])


class TestChatUI(unittest.TestCase):
    def test_banc_navigateur(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node absent")
        r = subprocess.run([node, str(ROOT / "tests" / "ui_chat_overlay.cjs"), str(app.HTML_FILE)],
                           capture_output=True, text=True, timeout=90)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        if o.get("skip"):
            self.skipTest(o["skip"])
        self.assertNotIn("fatal", o, o)
        self.assertEqual(o["errors"], [])
        self.assertTrue(o["closed"] and o["stored"])
        self.assertEqual((o["voice"], o["overflowX"], o["mission"]), ("Voix : OFF", False, "REPONSE"))
        self.assertEqual({c["header"] for c in o["calls"]}, {"1"})
        self.assertNotIn("run", [c["name"] for c in o["calls"]])                  # aucune mission lancée
        ups = [c for c in o["calls"] if c["name"] == "upload"]
        self.assertEqual([c["ok"] for c in ups], [False, True, True, True])       # une confirmation pour le lot
        self.assertTrue(all(c["files"] == 1 and c["sid"] for c in ups))           # un fichier par envoi, même session
        self.assertEqual(o["dialogs"], 2)
        self.assertEqual(o["late"], "Bonjour Clement")                            # sondage en retard : pas de doublon


if __name__ == "__main__":
    unittest.main()
