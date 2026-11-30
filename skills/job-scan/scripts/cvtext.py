#!/usr/bin/env python3
"""cvtext - extract the plain text of a CV file (Python 3.9+ standard library only).

The same file ships in job-scan and in cv-tailor, byte for byte. It never copies or uploads
anything, and it writes one file only when asked: --out-dir DIR writes the text to DIR/cv.txt
(mode 0600) inside a private folder (DIR is created 0700, or must already be 0700 and yours), so
CV text never lands world-readable in a shared temp folder.

  .docx        zipfile + xml.etree: header text, then the body in order (paragraphs, list items
               prefixed '- ', table rows as 'cell | cell'), then footer text. Tracked deletions
               are skipped, tracked insertions kept.
  .txt / .md   UTF-8 (a UTF-8 BOM is fine) or UTF-16 with a BOM; at most 200 KB.
  .pdf         NOT extracted here: the standard library has no PDF text decoder, and a partial
               one would silently drop text. extract() returns needs_read=True and the skill
               reads the PDF with Claude's Read tool, which sees the rendered pages.
  anything else (.doc, .rtf, .pages, .odt, ...): CVTextError asking for PDF, DOCX or plain text.

Refused for safety: a DOCX that is not a zip, more than 1000 members, any member over 20 MB
uncompressed, more than 50 MB in total, a large member that unpacks more than 100 times its packed
size, a Word XML part over 5 MB, a part that is not UTF-8 (a UTF-16 or UTF-32 part, a NUL byte, or
an XML declaration naming another encoding), and a part containing <!DOCTYPE or <!ENTITY. The
DTD check reads the decoded text that the XML parser is then given, so no byte encoding hides one.

Library
  extract(path) -> {"kind": "docx"|"txt"|"md"|"pdf", "text": str|None, "needs_read": bool}
  raises CVTextError(msg)
  write_private(text, out_dir) -> abs path of out_dir/cv.txt; raises CVTextError
CLI
  cvtext.py <path> [--text]   prints the extract() result as JSON (or the bare text with
                              --text); exit 0, 1 with {"error": msg} when refused, 2 usage
  cvtext.py <path> --out-dir <abs dir>
                              writes the text to <dir>/cv.txt (0600) and prints
                              {"kind", "path", "chars", "needs_read"} (a PDF writes nothing and
                              answers needs_read: true); exit 1 when the folder is not private.
                              Make the folder with: mktemp -d "${TMPDIR:-/tmp}/cv-tailor.XXXXXX"
"""
from __future__ import annotations

import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET

MAX_TEXT_BYTES = 200 * 1024
MAX_MEMBER_BYTES = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 50 * 1024 * 1024
MAX_MEMBERS = 1000
MAX_XML_BYTES = 5 * 1024 * 1024        # one Word XML part (document, header, footer)
RATIO_FLOOR = 1024 * 1024              # members this big or bigger must not unpack more than
MAX_RATIO = 100                        # MAX_RATIO times their packed size (a zip bomb)
EXPORT_HINT = "export it as PDF, DOCX or plain text"

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_UNSAFE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)", re.I)
# The encoding an XML declaration names, read from the first bytes only (bounded, no backtracking).
_DECL_ENC = re.compile(rb"\A(?:\xef\xbb\xbf)?\s*<\?xml[^>]{0,200}?encoding\s*=\s*[\"']([A-Za-z0-9._-]{1,40})[\"']")


class CVTextError(Exception):
    """The file cannot be read as a CV; the message says what to do instead."""


def extract(path: str) -> dict:
    """{"kind", "text", "needs_read"} for one CV file. See the module docstring."""
    if not os.path.isfile(path):
        raise CVTextError("no file at %s" % path)
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        try:
            with open(path, "rb") as fh:
                head = fh.read(1024)
        except OSError as e:
            raise CVTextError("cannot read %s: %s" % (path, e.strerror or e))
        if b"%PDF-" not in head:
            raise CVTextError("%s does not look like a PDF; %s" % (os.path.basename(path), EXPORT_HINT))
        return {"kind": "pdf", "text": None, "needs_read": True}
    if ext == ".docx":
        return {"kind": "docx", "text": _nonempty(_docx_text(path), path), "needs_read": False}
    if ext in (".txt", ".md", ".markdown", ".text"):
        kind = "txt" if ext in (".txt", ".text") else "md"
        return {"kind": kind, "text": _nonempty(_plain_text(path), path), "needs_read": False}
    raise CVTextError("cannot read %s files; %s" % (ext or "extension-less", EXPORT_HINT))


def _nonempty(text: str, path: str) -> str:
    if not text.strip():
        raise CVTextError("no text found in %s (is it a scanned image?); %s"
                          % (os.path.basename(path), EXPORT_HINT))
    return text


# ---------------------------------------------------------------------------------------------
# Plain text
# ---------------------------------------------------------------------------------------------

def _plain_text(path: str) -> str:
    try:
        size = os.path.getsize(path)
        if size > MAX_TEXT_BYTES:
            raise CVTextError("%s is %d KB; a CV text file may be at most %d KB"
                              % (os.path.basename(path), size // 1024, MAX_TEXT_BYTES // 1024))
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as e:
        raise CVTextError("cannot read %s: %s" % (path, e.strerror or e))
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = data.decode("utf-16")
        except UnicodeDecodeError:
            raise CVTextError("%s has a UTF-16 mark but is not valid UTF-16; save it as UTF-8"
                              % os.path.basename(path))
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise CVTextError("%s is not UTF-8 text; save it as UTF-8" % os.path.basename(path))
    return _tidy(text.replace("\r\n", "\n").replace("\r", "\n"))


def _tidy(text: str) -> str:
    lines = [ln.rstrip() for ln in text.split("\n")]
    out: list = []
    for ln in lines:
        if not ln and (not out or not out[-1]):
            continue
        out.append(ln)
    while out and not out[-1]:
        out.pop()
    return "\n".join(out) + ("\n" if out else "")


# ---------------------------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------------------------

def _part_order(name: str) -> tuple:
    m = re.search(r"(\d+)\.xml$", name)
    return (int(m.group(1)) if m else 0, name)


def _docx_text(path: str) -> str:
    if not zipfile.is_zipfile(path):
        raise CVTextError("%s is not a valid DOCX (a password-protected or old .doc file is "
                          "not one); %s" % (os.path.basename(path), EXPORT_HINT))
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as e:
        raise CVTextError("cannot open %s: %s; %s" % (os.path.basename(path), e, EXPORT_HINT))
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_MEMBERS:
            raise CVTextError("%s has %d zip members (a Word document has a few dozen); %s"
                              % (os.path.basename(path), len(infos), EXPORT_HINT))
        total = 0
        for info in infos:
            if info.file_size > MAX_MEMBER_BYTES:
                raise CVTextError("%s has a member over 20 MB (%s); %s"
                                  % (os.path.basename(path), info.filename, EXPORT_HINT))
            total += info.file_size
        if total > MAX_TOTAL_BYTES:
            raise CVTextError("%s unpacks to over 50 MB; %s" % (os.path.basename(path), EXPORT_HINT))
        for info in infos:
            if info.file_size >= RATIO_FLOOR and info.file_size > MAX_RATIO * max(info.compress_size, 1):
                raise CVTextError("%s has a member that unpacks %d times its packed size (%s); %s"
                                  % (os.path.basename(path), info.file_size // max(info.compress_size, 1),
                                     info.filename, EXPORT_HINT))
        names = {i.filename for i in infos}
        if "word/document.xml" not in names:
            raise CVTextError("%s has no word/document.xml, so it is not a Word document; %s"
                              % (os.path.basename(path), EXPORT_HINT))
        headers = sorted((n for n in names if re.fullmatch(r"word/header\d*\.xml", n)), key=_part_order)
        footers = sorted((n for n in names if re.fullmatch(r"word/footer\d*\.xml", n)), key=_part_order)
        chunks: list = []
        try:
            for part in headers:
                chunks.extend(_blocks(_parse(zf, part, path)))
            body = _parse(zf, "word/document.xml", path).find(W + "body")
            if body is not None:
                chunks.extend(_blocks(body))
            for part in footers:
                chunks.extend(_blocks(_parse(zf, part, path)))
        except RecursionError:
            raise CVTextError("%s nests its XML too deeply to be a Word document; %s"
                              % (os.path.basename(path), EXPORT_HINT))
    return _tidy("\n".join(chunks))


def _xml_text(data: bytes, part: str, path: str) -> str:
    """A Word XML part as the text the parser will read: UTF-8 only. Word writes UTF-8; a UTF-16
    or UTF-32 part (by BOM, by NUL bytes, or by its declaration) is refused, because the parser
    would decode it differently from a check that reads bytes."""
    name = os.path.basename(path)
    if len(data) > MAX_XML_BYTES:
        raise CVTextError("%s: %s is over %d MB; %s" % (name, part, MAX_XML_BYTES // (1024 * 1024),
                                                         EXPORT_HINT))
    if data.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in data:
        raise CVTextError("%s: %s is not UTF-8 (Word writes UTF-8); %s" % (name, part, EXPORT_HINT))
    m = _DECL_ENC.match(data)
    if m and m.group(1).lower() not in (b"utf-8", b"utf8"):
        raise CVTextError("%s: %s declares the encoding %s, not UTF-8; %s"
                          % (name, part, m.group(1).decode("ascii"), EXPORT_HINT))
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise CVTextError("%s: %s is not valid UTF-8; %s" % (name, part, EXPORT_HINT))
    if _UNSAFE.search(text):
        raise CVTextError("%s contains a DOCTYPE or ENTITY declaration in %s, which a Word "
                          "document never needs; %s" % (name, part, EXPORT_HINT))
    return text


def _parse(zf: zipfile.ZipFile, part: str, path: str):
    # The checked text itself goes to the parser: a str is always parsed as UTF-8, whatever its
    # declaration says, so the parser reads exactly the characters _xml_text checked.
    text = _xml_text(zf.read(part), part, path)
    text = re.sub(r"\A\s*<\?xml[^>]{0,200}?\?>", "", text, count=1)
    try:
        return ET.fromstring(text)
    except ET.ParseError as e:
        raise CVTextError("%s: %s is not valid XML (%s); %s"
                          % (os.path.basename(path), part, e, EXPORT_HINT))


def _blocks(container) -> list:
    """Text lines of a body, header, footer or table cell, in document order."""
    out: list = []
    for child in container:
        tag = child.tag
        if tag == W + "p":
            out.append(_paragraph(child))
        elif tag == W + "tbl":
            for row in child.findall(W + "tr"):
                cells = []
                for cell in row.findall(W + "tc"):
                    cells.append(" ".join(t for t in _blocks(cell) if t.strip()).strip())
                if any(cells):
                    out.append(" | ".join(cells))
        elif tag in (W + "sdt", W + "customXml", W + "sdtContent"):
            inner = child.find(W + "sdtContent") if tag == W + "sdt" else child
            if inner is not None:
                out.extend(_blocks(inner))
    return out


def _paragraph(p) -> str:
    parts: list = []
    _runs(p, parts)
    text = "".join(parts)
    ppr = p.find(W + "pPr")
    if ppr is not None and ppr.find(W + "numPr") is not None and text.strip():
        text = "- " + text.lstrip()
    return text


def _runs(el, parts: list) -> None:
    for child in el:
        tag = child.tag
        if tag in (W + "delText", W + "instrText", W + "del", W + "pPr", W + "rPr",
                   MC + "Fallback"):
            continue
        if tag == W + "t":
            parts.append(child.text or "")
        elif tag == W + "tab":
            parts.append("\t")
        elif tag in (W + "br", W + "cr"):
            parts.append("\n")
        elif tag == W + "noBreakHyphen":
            parts.append("-")
        else:
            _runs(child, parts)


# ---------------------------------------------------------------------------------------------
# Private output
# ---------------------------------------------------------------------------------------------

OUT_NAME = "cv.txt"


def write_private(text: str, out_dir: str) -> str:
    """Write text to out_dir/cv.txt, mode 0600. out_dir must be absolute; it is created 0700
    when missing, and an existing one must be a real folder you own with no group or other
    access (what mktemp -d makes). Never follows a symlink at the file name."""
    if not os.path.isabs(out_dir):
        raise CVTextError("--out-dir must be an absolute path: %s" % out_dir)
    if not os.path.lexists(out_dir):
        try:
            os.mkdir(out_dir, 0o700)
        except OSError as e:
            raise CVTextError("cannot create %s: %s" % (out_dir, e.strerror or e))
        os.chmod(out_dir, 0o700)
    st = os.lstat(out_dir)
    if not os.path.isdir(out_dir) or os.path.islink(out_dir):
        raise CVTextError("%s is not a folder" % out_dir)
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise CVTextError("%s belongs to another user; make a private folder with "
                          'mktemp -d "${TMPDIR:-/tmp}/cv-tailor.XXXXXX"' % out_dir)
    if st.st_mode & 0o077:
        raise CVTextError("%s is readable by other users (mode %o); make a private folder with "
                          'mktemp -d "${TMPDIR:-/tmp}/cv-tailor.XXXXXX"' % (out_dir, st.st_mode & 0o777))
    path = os.path.join(out_dir, OUT_NAME)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as e:
        raise CVTextError("cannot write %s: %s" % (path, e.strerror or e))
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        os.chmod(path, 0o600)
        fh.write(text)
    return path


# ---------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------

def main(argv=None) -> int:
    import json
    args = list(sys.argv[1:] if argv is None else argv)
    as_text = "--text" in args
    args = [a for a in args if a != "--text"]
    out_dir = None
    if "--out-dir" in args:
        i = args.index("--out-dir")
        if i + 1 >= len(args) or as_text:
            args = []
        else:
            out_dir = args[i + 1]
            del args[i:i + 2]
    if len(args) != 1 or args[0].startswith("-"):
        sys.stderr.write("usage: cvtext.py <cv.docx|cv.txt|cv.md|cv.pdf> [--text | --out-dir <abs dir>]\n")
        return 2
    try:
        res = extract(args[0])
        if out_dir is not None and not res["needs_read"]:
            path = write_private(res["text"], out_dir)
            res = {"kind": res["kind"], "path": path, "chars": len(res["text"]), "needs_read": False}
    except CVTextError as e:
        sys.stdout.write(json.dumps({"error": str(e)}, ensure_ascii=False) + "\n")
        return 1
    if as_text:
        if res["needs_read"]:
            sys.stderr.write("cvtext: %s is a PDF: read it with Claude's Read tool\n" % args[0])
            return 1
        sys.stdout.write(res["text"])
        return 0
    sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
