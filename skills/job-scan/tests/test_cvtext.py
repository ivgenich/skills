"""Tests for scripts/cvtext.py, the shared CV text extractor (byte-identical in job-scan and
cv-tailor). Standard library unittest; pytest collects it too. Every DOCX is built here with
zipfile, from a fictional CV, so no binary fixture is checked in.

    python3 -m unittest tests/test_cvtext.py        (from the skill folder)
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
TOOL = os.path.join(SCRIPTS, "cvtext.py")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import cvtext as C  # noqa: E402

NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
      'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"')


def run(text: str) -> str:
    return '<w:r><w:t xml:space="preserve">%s</w:t></w:r>' % text


def para(*runs: str, numbered: bool = False) -> str:
    ppr = '<w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>' if numbered else ""
    return "<w:p>%s%s</w:p>" % (ppr, "".join(runs))


def doc(body: str) -> str:
    return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document %s><w:body>%s</w:body></w:document>' % (NS, body)


def part(root: str, body: str) -> str:
    return '<?xml version="1.0" encoding="UTF-8"?><w:%s %s>%s</w:%s>' % (root, NS, body, root)


CV_BODY = "".join([
    para(run("Dana Example")),
    para(run("Backend Team Lead"), "<w:r><w:tab/></w:r>", run("Austin, TX")),
    para(run("Experience")),
    '<w:tbl><w:tr><w:tc>%s</w:tc><w:tc>%s</w:tc></w:tr>'
    '<w:tr><w:tc>%s</w:tc><w:tc>%s</w:tc></w:tr></w:tbl>' % (
        para(run("Acme Robotics")), para(run("2021 – Present")),
        para(run("Example Labs")), para(run("2015 – 2021"))),
    para(run("Leads a team of seven engineers."), numbered=True),
    para(run("Built "), '<w:del><w:r><w:delText>Go and </w:delText></w:r></w:del>',
         '<w:ins><w:r><w:t>Rails and </w:t></w:r></w:ins>', run("Spring Boot services."), numbered=True),
    para(run("Line one"), "<w:r><w:br/></w:r>", run("line two")),
    para('<w:hyperlink><w:r><w:t>github.com/dana-example</w:t></w:r></w:hyperlink>'),
    para('<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>HYPERLINK x</w:instrText></w:r>',
         run("dana@example.com")),
    para('<mc:AlternateContent><mc:Choice Requires="wps">%s</mc:Choice><mc:Fallback>%s</mc:Fallback>'
         '</mc:AlternateContent>' % (run("Shelf Scout"), run("FALLBACK COPY"))),
    '<w:sdt><w:sdtContent>%s</w:sdtContent></w:sdt>' % para(run("Inside a content control")),
    para(),
    para(),
    '<w:tbl><w:tr><w:tc>%s</w:tc><w:tc><w:tbl><w:tr><w:tc>%s</w:tc></w:tr></w:tbl></w:tc></w:tr></w:tbl>' % (
        para(run("Outer")), para(run("Inner"))),
    '<w:sectPr/>',
])


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cvtext-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def path(self, name: str) -> str:
        return os.path.join(self.tmp, name)

    def docx(self, members: dict, name: str = "cv.docx") -> str:
        p = self.path(name)
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as zf:
            for k, v in members.items():
                zf.writestr(k, v)
        return p

    def write(self, name: str, data: bytes) -> str:
        p = self.path(name)
        with open(p, "wb") as fh:
            fh.write(data)
        return p

    def refused(self, path: str, *needles: str) -> str:
        with self.assertRaises(C.CVTextError) as cm:
            C.extract(path)
        msg = str(cm.exception)
        for n in needles:
            self.assertIn(n, msg)
        return msg


class Docx(Base):
    def cv(self) -> dict:
        return C.extract(self.docx({
            "[Content_Types].xml": "<Types/>",
            "word/document.xml": doc(CV_BODY),
            "word/header1.xml": part("hdr", para(run("HEADER: Dana Example"))),
            "word/header10.xml": part("hdr", para(run("HEADER TEN"))),
            "word/header2.xml": part("hdr", para(run("HEADER TWO"))),
            "word/footer1.xml": part("ftr", para(run("FOOTER: dana@example.com"))),
        }))

    def test_result_shape(self):
        res = self.cv()
        self.assertEqual(set(res), {"kind", "text", "needs_read"})
        self.assertEqual((res["kind"], res["needs_read"]), ("docx", False))
        self.assertTrue(res["text"].endswith("\n"))

    def test_order_headers_body_footers(self):
        lines = self.cv()["text"].split("\n")
        self.assertEqual(lines[:4], ["HEADER: Dana Example", "HEADER TWO", "HEADER TEN", "Dana Example"])
        self.assertEqual(lines[-2:], ["FOOTER: dana@example.com", ""])

    def test_tab_table_list_tracked_changes(self):
        text = self.cv()["text"]
        self.assertIn("Backend Team Lead\tAustin, TX\n", text)
        self.assertIn("Acme Robotics | 2021 – Present\nExample Labs | 2015 – 2021\n", text)
        self.assertIn("- Leads a team of seven engineers.\n", text)
        self.assertIn("- Built Rails and Spring Boot services.\n", text)
        self.assertNotIn("Go and", text)

    def test_breaks_links_fields_alternate_content(self):
        text = self.cv()["text"]
        self.assertIn("Line one\nline two\n", text)
        self.assertIn("github.com/dana-example\n", text)
        self.assertIn("\ndana@example.com\n", text)
        self.assertNotIn("HYPERLINK", text)
        self.assertIn("Shelf Scout\n", text)
        self.assertNotIn("FALLBACK", text)
        self.assertIn("Inside a content control\n", text)

    def test_nested_table_once(self):
        text = self.cv()["text"]
        self.assertIn("Outer | Inner\n", text)
        self.assertEqual(text.count("Inner"), 1)

    def test_blank_paragraphs_collapse(self):
        self.assertNotIn("\n\n\n", self.cv()["text"])

    def test_identical_input_identical_output(self):
        self.assertEqual(self.cv(), self.cv())

    def test_not_a_zip(self):
        p = self.write("cv.docx", b"\xd0\xcf\x11\xe0 an old OLE .doc renamed")
        self.refused(p, "not a valid DOCX", C.EXPORT_HINT)

    def test_no_document_part(self):
        p = self.docx({"word/other.xml": "<x/>"})
        self.refused(p, "word/document.xml", C.EXPORT_HINT)

    def test_doctype_and_entity_refused(self):
        bomb = ('<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]>'
                '<w:document %s><w:body>%s</w:body></w:document>' % (NS, para(run("&lol;"))))
        self.refused(self.docx({"word/document.xml": bomb}), "DOCTYPE or ENTITY")
        ent = '<?xml version="1.0"?><!ENTITY x "y"><w:hdr %s/>' % NS
        p = self.docx({"word/document.xml": doc(CV_BODY), "word/header1.xml": ent}, "h.docx")
        self.refused(p, "header1.xml")
        lower = doc(CV_BODY).replace("<w:body>", "<w:body><!-- --><!doctype x>")
        self.refused(self.docx({"word/document.xml": lower}, "l.docx"), "DOCTYPE")

    def test_doctype_in_a_utf16_part_refused(self):
        # Security audit B-10: the DOCTYPE guard read raw bytes, so a UTF-16 part (BOM, or none)
        # hid its DOCTYPE and the entity chain expanded. Parts must be UTF-8 now.
        lol = ('<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE d [<!ENTITY a "lol">'
               '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;"><!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]>'
               '<w:document %s><w:body>%s</w:body></w:document>' % (NS, para(run("&c;"))))
        for name, data in (("bom.docx", b"\xff\xfe" + lol.encode("utf-16-le")),
                           ("be.docx", b"\xfe\xff" + lol.encode("utf-16-be")),
                           ("nobom.docx", lol.encode("utf-16-le"))):
            msg = self.refused(self.docx({"word/document.xml": data}, name), "not UTF-8")
            self.assertNotIn("lol", msg)

    def test_part_declaring_another_encoding_refused(self):
        latin = doc(para(run("Dana Example"))).replace('encoding="UTF-8"', 'encoding="ISO-8859-1"')
        self.refused(self.docx({"word/document.xml": latin}), "ISO-8859-1", "not UTF-8")
        bad = doc(para(run("Dana Example"))).encode("utf-8").replace(b"Dana", b"D\xe9na")
        self.refused(self.docx({"word/document.xml": bad}, "b.docx"), "not valid UTF-8")
        bom = b"\xef\xbb\xbf" + doc(para(run("Dana Example"))).encode("utf-8")
        self.assertEqual(C.extract(self.docx({"word/document.xml": bom}, "u.docx"))["text"], "Dana Example\n")

    def test_too_many_members(self):
        members = {"word/document.xml": doc(para(run("Dana Example")))}
        members.update(("word/media/i%d.bin" % i, b"x") for i in range(1000))   # 1001 members
        self.refused(self.docx(members), "zip members")

    def test_member_that_unpacks_far_beyond_its_packed_size(self):
        p = self.docx({"word/document.xml": doc(para(run("Dana Example"))),
                       "word/media/bomb.bin": b"\0" * (2 * 1024 * 1024)})
        self.refused(p, "times its packed size", "word/media/bomb.bin")

    def test_oversized_xml_part(self):
        big = doc(para(run("x" * (5 * 1024 * 1024 + 10))))
        p = self.path("big.docx")
        with zipfile.ZipFile(p, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr("word/document.xml", big)
        self.refused(p, "word/document.xml", "over 5 MB")

    def test_deep_nesting_is_refused_not_a_traceback(self):
        deep = "<w:hyperlink>" * 5000 + run("deep") + "</w:hyperlink>" * 5000
        self.refused(self.docx({"word/document.xml": doc("<w:p>%s</w:p>" % deep)}), "nests")

    def test_oversized_member(self):
        p = self.docx({"word/document.xml": doc(CV_BODY),
                       "word/media/big.bin": b"\0" * (C.MAX_MEMBER_BYTES + 1)})
        self.refused(p, "over 20 MB", "word/media/big.bin")

    def test_oversized_total(self):
        chunk = b"\0" * (C.MAX_MEMBER_BYTES - 1)
        p = self.docx({"word/document.xml": doc(CV_BODY), "word/media/a.bin": chunk,
                       "word/media/b.bin": chunk, "word/media/c.bin": chunk})
        self.refused(p, "over 50 MB")

    def test_invalid_xml(self):
        self.refused(self.docx({"word/document.xml": "<w:document"}), "not valid XML")

    def test_empty_document(self):
        self.refused(self.docx({"word/document.xml": doc(para())}), "no text found")

    def test_uppercase_extension(self):
        p = self.docx({"word/document.xml": doc(para(run("Dana Example")))}, "CV.DOCX")
        self.assertEqual(C.extract(p)["text"], "Dana Example\n")


class PlainText(Base):
    def test_utf8_txt_and_md(self):
        res = C.extract(self.write("cv.txt", "Dana Example\r\nAustin, TX  \n\n\n\nAcme\n\n".encode()))
        self.assertEqual(res, {"kind": "txt", "text": "Dana Example\nAustin, TX\n\nAcme\n", "needs_read": False})
        res = C.extract(self.write("cv.md", "# Dana Example\n- Acme — 2021 – Present\n".encode()))
        self.assertEqual(res["kind"], "md")
        self.assertIn("– Present", res["text"])

    def test_boms(self):
        self.assertEqual(C.extract(self.write("a.txt", "﻿Dana".encode("utf-8")))["text"], "Dana\n")
        self.assertEqual(C.extract(self.write("b.txt", "Dana – TX".encode("utf-16")))["text"], "Dana – TX\n")
        self.assertEqual(C.extract(self.write("c.txt", b"\xfe\xff" + "Dana".encode("utf-16-be")))["text"],
                         "Dana\n")

    def test_not_utf8(self):
        self.refused(self.write("cv.txt", "Daná".encode("latin-1")), "save it as UTF-8")

    def test_size_cap(self):
        self.refused(self.write("cv.txt", b"a" * (C.MAX_TEXT_BYTES + 1)), "at most 200 KB")
        self.assertEqual(C.extract(self.write("ok.txt", b"a" * C.MAX_TEXT_BYTES))["kind"], "txt")

    def test_blank_file(self):
        self.refused(self.write("cv.txt", b"\n \n"), "no text found")


class OtherKinds(Base):
    def test_pdf_needs_read(self):
        p = self.write("cv.pdf", b"%PDF-1.7\n%fake\n")
        self.assertEqual(C.extract(p), {"kind": "pdf", "text": None, "needs_read": True})

    def test_fake_pdf(self):
        self.refused(self.write("cv.pdf", b"PK\x03\x04 a zip, not a PDF"), "does not look like a PDF")

    def test_unsupported_formats(self):
        for ext in (".doc", ".rtf", ".pages", ".odt", ".html", ""):
            with self.subTest(ext=ext):
                self.refused(self.write("cv" + ext, b"x"), "export it as PDF, DOCX or plain text")

    def test_missing_file(self):
        self.refused(self.path("nope.docx"), "no file at")


class Cli(Base):
    def tool(self, *args):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", HOME=self.tmp)
        p = subprocess.run([sys.executable, TOOL] + list(args), capture_output=True, text=True,
                           env=env, cwd=self.tmp)
        return p.returncode, p.stdout, p.stderr

    def test_json_text_and_errors(self):
        p = self.write("cv.txt", b"Dana Example\n")
        rc, out, _ = self.tool(p)
        self.assertEqual((rc, json.loads(out)["text"]), (0, "Dana Example\n"))
        self.assertEqual(self.tool(p, "--text")[:2], (0, "Dana Example\n"))
        rc, out, _ = self.tool(self.write("cv.rtf", b"x"))
        self.assertEqual(rc, 1)
        self.assertIn("export it as", json.loads(out)["error"])
        rc, _, err = self.tool(self.write("cv.pdf", b"%PDF-1.4"), "--text")
        self.assertEqual(rc, 1)
        self.assertIn("Read tool", err)
        self.assertEqual(self.tool()[0], 2)
        self.assertEqual(self.tool("a", "b")[0], 2)

    def test_stdlib_only(self):
        with open(TOOL, encoding="utf-8") as fh:
            src = fh.read()
        mods = set(re.findall(r"^\s*(?:import|from)\s+([A-Za-z_][\w.]*)", src, re.M))
        self.assertLessEqual(mods, {"__future__", "json", "os", "re", "sys", "zipfile",
                                    "xml.etree.ElementTree"})

    def test_out_dir_writes_0600_inside_a_private_dir(self):
        # E2E D2: CV text once landed 0644 in a literal /tmp file the model picked.
        p = self.write("cv.txt", b"Dana Example\n")
        out = os.path.join(self.tmp, "priv")
        rc, stdout, _ = self.tool(p, "--out-dir", out)
        self.assertEqual(rc, 0, stdout)
        res = json.loads(stdout)
        self.assertEqual(res["path"], os.path.join(out, "cv.txt"))
        self.assertNotIn("text", res)
        self.assertEqual(os.stat(out).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(res["path"]).st_mode & 0o777, 0o600)
        with open(res["path"], encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "Dana Example\n")
        rc, stdout, _ = self.tool(p, "--out-dir", out)            # an existing 0700 dir is fine
        self.assertEqual(rc, 0, stdout)

    def test_out_dir_refuses_a_shared_or_relative_dir(self):
        p = self.write("cv.txt", b"Dana Example\n")
        shared = os.path.join(self.tmp, "shared")
        os.mkdir(shared)
        os.chmod(shared, 0o755)
        rc, stdout, _ = self.tool(p, "--out-dir", shared)
        self.assertEqual(rc, 1)
        self.assertIn("mktemp -d", json.loads(stdout)["error"])
        self.assertEqual(os.listdir(shared), [])
        self.assertEqual(self.tool(p, "--out-dir", "rel")[0], 1)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "rel")))
        self.assertEqual(self.tool(p, "--out-dir")[0], 2)
        self.assertEqual(self.tool(p, "--text", "--out-dir", shared)[0], 2)

    def test_out_dir_pdf_writes_nothing(self):
        out = os.path.join(self.tmp, "priv")
        rc, stdout, _ = self.tool(self.write("cv.pdf", b"%PDF-1.4"), "--out-dir", out)
        self.assertEqual((rc, json.loads(stdout)["needs_read"]), (0, True))
        self.assertFalse(os.path.exists(os.path.join(out, "cv.txt")))

    def test_never_writes(self):
        p = self.docx({"word/document.xml": doc(CV_BODY)})
        before = sorted(os.listdir(self.tmp))
        self.tool(p)
        C.extract(p)
        self.assertEqual(sorted(os.listdir(self.tmp)), before)


if __name__ == "__main__":
    unittest.main()
