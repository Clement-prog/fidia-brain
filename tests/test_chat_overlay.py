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
        res = ci.ingest_bytes(self.base, self.sid, "evil.exe", b"MZ\x90\x00\x03")      # tout format : gardé, jamais lancé
        e = res["added"][0]
        self.assertEqual((e["statut"], e["extrait"]), ("binaire", ""))
        self.assertIn("exécutable Windows", e["info"])
        self.assertEqual(os.stat(e["chemin"]).st_mode & 0o777, 0o644)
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


SML = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _make_xlsx(macro: bool = False, doctype: str = "") -> bytes:
    entries = [
        ("xl/workbook.xml", (f'<workbook xmlns="{SML}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/'
                             'relationships"><sheets><sheet name="Synthese" sheetId="1" r:id="rId1"/>'
                             '<sheet name="Equity GPS" sheetId="2" r:id="rId2" state="hidden"/></sheets></workbook>').encode(), None),
        ("xl/_rels/workbook.xml.rels", b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
         b'<Relationship Id="rId1" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Target="/xl/worksheets/s2.xml"/>'
         b'</Relationships>', None),
        ("xl/sharedStrings.xml", (doctype + f'<sst xmlns="{SML}"><si><t>Pays</t></si><si><t>Score</t></si>'
                                  '<si><r><t>Fra</t></r><r><t>nce</t></r></si></sst>').encode(), None),
        ("xl/worksheets/sheet1.xml", (f'<worksheet xmlns="{SML}"><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c>'
                                      '<c r="B1" t="s"><v>1</v></c></row><row r="2"><c r="A2" t="s"><v>2</v></c>'
                                      '<c r="B2"><f>SUM(Z1:Z9)</f><v>7.5</v></c></row></sheetData></worksheet>').encode(), None),
        ("xl/worksheets/s2.xml", (f'<worksheet xmlns="{SML}"><sheetData><row><c t="inlineStr"><is><t>USA</t></is></c>'
                                  '<c t="b"><v>1</v></c></row></sheetData></worksheet>').encode(), None),
    ]
    if macro:
        entries.append(("xl/vbaProject.bin", b"\x00macro", None))
    return _make_zip(entries)


def _make_pptx() -> bytes:
    a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    slide = lambda t: f'<p:sld xmlns:p="p" xmlns:a="{a}"><a:p><a:r><a:t>{t}</a:t></a:r></a:p></p:sld>'.encode()
    return _make_zip([("ppt/slides/slide2.xml", slide("Allocation"), None), ("ppt/slides/slide1.xml", slide("Titre deck"), None),
                      ("ppt/notesSlides/notesSlide1.xml", slide("Note orateur"), None)])


def _make_odf(kind: str) -> bytes:
    ns = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
          'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
          'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"')
    if kind == "ods":
        body = ('<table:table table:name="Taux"><table:table-row><table:table-cell><text:p>Bund</text:p></table:table-cell>'
                '<table:table-cell><text:p>2,6</text:p></table:table-cell>'
                '<table:table-cell table:number-columns-repeated="1000"/></table:table-row></table:table>')
    else:
        body = '<text:h>Note</text:h><text:p>Bonjour<text:s/>Joris</text:p>'
    xml = f'<office:document-content {ns}><office:body><office:text>{body}</office:text></office:body></office:document-content>'
    return _make_zip([("mimetype", b"application/vnd.oasis.opendocument", None), ("content.xml", xml.encode(), None)])


def _make_tgz(members) -> bytes:
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data, kind in members:
            info = tarfile.TarInfo(name)
            info.mode = 0o755
            if kind == "sym":
                info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
                tf.addfile(info)
            elif kind == "fifo":
                info.type = tarfile.FIFOTYPE
                tf.addfile(info)
            else:
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


EML = (b"From: Alice <a@exemple.fr>\r\nTo: b@exemple.fr\r\nSubject: Point marche\r\nMIME-Version: 1.0\r\n"
       b"Content-Type: multipart/mixed; boundary=X\r\n\r\n--X\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n"
       b"Corps du message\r\n--X\r\nContent-Type: application/pdf\r\nContent-Disposition: attachment; filename=note.pdf"
       b"\r\n\r\nJVBERi0=\r\n--X--\r\n")


class TestFormatsUniversels(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self.tmp.name)
        self.sid = ci.new_session_id()

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, name, data):
        return ci.ingest_bytes(self.base, self.sid, name, data)["added"]

    def test_xlsx_onglets_et_valeurs_en_cache(self):
        e = self.add("egps.xlsm", _make_xlsx(macro=True))[0]
        self.assertEqual(e["statut"], "lu", e["info"])
        self.assertIn("2 onglet(s) : Synthese, Equity GPS", e["info"])
        self.assertIn("macros présentes, jamais exécutées", e["info"])
        self.assertIn("Pays | Score", e["extrait"])
        self.assertIn("France | 7.5", e["extrait"])                   # valeur en cache, formule jamais évaluée
        self.assertNotIn("SUM", e["extrait"])
        self.assertIn("« Equity GPS » (masqué)", e["extrait"])
        self.assertIn("USA | VRAI", e["extrait"])

    def test_xlsx_entites_refusees_et_chiffre(self):
        bomb = '<!DOCTYPE sst [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;">]>'
        e = self.add("piege.xlsx", _make_xlsx(doctype=bomb))[0]
        self.assertEqual(e["statut"], "erreur")
        self.assertIn("entités", e["info"])
        e = self.add("protege.xlsx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)[0]
        self.assertEqual(e["statut"], "erreur")
        self.assertIn("mot de passe", e["info"])

    def test_xlsx_partie_trop_lourde(self):
        with mock.patch.object(ci, "MAX_OFFICE_XML_BYTES", 100):
            e = self.add("gros.xlsx", _make_xlsx())[0]
        self.assertEqual(e["statut"], "erreur")
        self.assertIn("trop volumineuse", e["info"])

    def test_pptx_odt_ods_eml_html(self):
        p = self.add("deck.pptx", _make_pptx())[0]
        self.assertEqual(p["statut"], "lu", p["info"])
        self.assertLess(p["extrait"].index("Titre deck"), p["extrait"].index("Allocation"))
        self.assertIn("[Notes] Note orateur", p["extrait"])
        o = self.add("note.odt", _make_odf("odt"))[0]
        self.assertIn("Bonjour Joris", o["extrait"])
        s = self.add("taux.ods", _make_odf("ods"))[0]
        self.assertIn("Bund | 2,6", s["extrait"])
        m = self.add("mail.eml", EML)[0]
        self.assertIn("Sujet : Point marche", m["extrait"])
        self.assertIn("Corps du message", m["extrait"])
        self.assertIn("note.pdf (application/pdf)", m["extrait"])
        h = self.add("page.html", b"<html><script>alert(1)</script><h1>Titre</h1><p>A &amp; B</p></html>")[0]
        self.assertEqual(h["extrait"], "Titre\nA & B")

    def test_texte_sans_extension_et_binaire(self):
        t = self.add("LISEZMOI", "Réunion à 9h".encode())[0]
        self.assertEqual((t["statut"], t["extrait"]), ("lu", "Réunion à 9h"))
        b = self.add("donnees.bin", bytes(range(256)) * 4)[0]
        self.assertEqual(b["statut"], "binaire")
        for f in (t, b):
            self.assertEqual(os.stat(f["chemin"]).st_mode & 0o111, 0)

    def test_tar_gz_valide_et_pieges(self):
        added = self.add("lot.tar.gz", _make_tgz([("d/a.txt", b"bonjour", None), ("run.sh", b"echo x", None)]))
        self.assertEqual(sorted(a["nom"] for a in added), ["d/a.txt", "run.sh"])
        for a in added:
            self.assertEqual(os.stat(a["chemin"]).st_mode & 0o777, 0o644)
            self.assertEqual(a["origine"], "lot.tar.gz")
        sdir = ci.session_dir(self.base, self.sid)
        self.assertEqual(list(sdir.glob("tmp_*")), [])                     # archive brute effacée
        before = sorted(p.name for p in sdir.rglob("*"))
        for name, members in (("slip.tgz", [("../evil", b"x", None)]), ("abs.tgz", [("/etc/x", b"x", None)]),
                              ("lien.tgz", [("ok.txt", b"x", None), ("l", b"", "sym")]),
                              ("tube.tgz", [("f", b"", "fifo")])):
            with self.assertRaises(ci.IngestError, msg=name):
                self.add(name, _make_tgz(members))
        with self.assertRaises(ci.IngestError) as cm:                     # bombe : 30 Mo de zéros
            self.add("bombe.tgz", _make_tgz([("z.bin", b"\x00" * (30 * 1024 * 1024), None)]))
        self.assertEqual(cm.exception.code, 422)
        self.assertEqual(sorted(p.name for p in sdir.rglob("*")), before)  # tout ou rien
        with self.assertRaises(ci.IngestError):
            self.add("faux.tgz", b"pas une archive")

    def test_contexte_mission_chemin_reel(self):
        self.add("a.txt", b"bonjour")
        real = ci.build_context(self.base, self.sid, mount_root=None)
        sdir = str(ci.session_dir(self.base, self.sid))
        self.assertIn(f"→ {sdir}/a.txt", real)
        self.assertIn("n'exécute jamais", real)
        ro = ci.build_context(self.base, self.sid)
        self.assertNotIn(sdir, ro)
        self.assertIn(cs.UPLOAD_MOUNT + "/a.txt", ro)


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

    def test_lancer_mission_avec_pieces_jointes(self):
        code, d = self._upload([("tableau.csv", b"a,b\n1,2")])
        self.assertEqual(code, 200, d)
        sid = d["session_id"]
        seen = {}

        def fake_start(agent, folder, prompt, **kw):
            seen.update(kw, agent=agent, folder=folder)
            return {"ok": True, "id": 1}
        with mock.patch.object(app, "console_agents", return_value=[{"id": "claude"}]), \
                mock.patch.object(app.JOB, "start", side_effect=fake_start):
            code, r = self._post_json("api/run", {"agent": "claude", "folder": "auto", "prompt": "Analyse",
                                                  "session_id": sid})
            self.assertEqual(code, 200, r)
            self.assertIn(str(self.base / sid / "tableau.csv"), seen["attachments"])
            self.assertIn("a,b", seen["attachments"])
            seen.clear()
            self._post_json("api/run", {"agent": "claude", "folder": "auto", "prompt": "Sans pièce"})
            self.assertEqual(seen["attachments"], "")
            code, r = self._post_json("api/run", {"agent": "claude", "folder": "auto", "prompt": "x",
                                                  "session_id": "../etc"})
            self.assertEqual(code, 400)
        system = app.system_prompt("auto", "/srv", time.time(), "PIÈCES JOINTES X")
        self.assertTrue(system.endswith("PIÈCES JOINTES X"))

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
        self.assertEqual((o["dialogsChat"], o["dialogs"]), (2, 3))               # + 1 confirmation côté Mission
        self.assertEqual(o["late"], "Bonjour Clement")                            # sondage en retard : pas de doublon
        # Bloc Mission : Joindre sans filtre de format, panier partagé avec Carbon, session transmise à « Lancer ».
        self.assertEqual((o["missionAccept"], o["chatAccept"]), (None, None))
        self.assertIn("egps.xlsx (lu)", o["missionPills"])
        self.assertIn("Vider", o["missionPills"])
        self.assertEqual(o["chatPills"], "egps.xlsx (lu)")
        mc = o["mission_calls"]
        self.assertEqual([c["name"] for c in mc], ["upload", "upload", "run"])
        self.assertTrue(all(c["header"] == "1" for c in mc if c["name"] == "upload"))
        self.assertEqual(json.loads(mc[-1]["body"])["session_id"], "a" * 32)
        self.assertEqual(o["overflowMission"], [{"x": False, "y": False}] * 2)   # 390 px puis 1440 px


if __name__ == "__main__":
    unittest.main()
