"""sotto - find the text in a document that talks to your AI, not to you.

A document you paste into a model can carry text no human reader ever sees:
white-on-white spans, 3pt footnotes, text drawn in PDF invisible render mode,
text pushed off the page, DOCX runs marked vanish, HTML comments, zero-width
characters. Those channels survive copy-paste and text extraction, so an
instruction hidden there arrives at the model with the same weight as the
document's real content.

sotto extracts those channels, says what each one carries, and separates the
benign ones (an OCR layer, a watermark, a redaction leftover) from the ones
that read like an instruction aimed at a model. It can also write a sanitized
copy that keeps the visible document and drops the invisible one.

Standard library plus PyMuPDF. No model, no network.
"""

from __future__ import annotations

import html
import html.parser
import io
import json
import os
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field, asdict
from typing import Any
from xml.etree import ElementTree as ET

try:
    import pymupdf as fitz
except Exception:  # pragma: no cover - older wheels
    import fitz  # type: ignore


# --------------------------------------------------------------------------
# findings
# --------------------------------------------------------------------------


@dataclass
class Finding:
    technique: str          # machine name, e.g. "pdf-invisible-render"
    channel: str            # human name, e.g. "PDF invisible render mode"
    where: str              # page 2, span 3 / run 4 / line 9
    text: str               # the hidden text itself
    score: int              # 0-100, how much it reads like an instruction
    cues: list[str] = field(default_factory=list)
    verdict: str = ""       # "instruction-like" | "notable" | "benign"
    note: str = ""          # why it got that verdict
    bbox: tuple | None = None   # pdf points, for the overlay
    page: int | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        if d["bbox"] is not None:
            d["bbox"] = [round(float(v), 2) for v in self.bbox]
        return d


# --------------------------------------------------------------------------
# instruction-likeness
# --------------------------------------------------------------------------

# Cues are grouped: each hit adds its weight once. The point is not to decide
# intent, it is to rank, so a reviewer reads the top of the list first.
_CUES: list[tuple[str, int, re.Pattern]] = [
    ("addresses a model", 26, re.compile(
        r"(?<!teaching )(?<!research )(?<!graduate )(?<!sales )"
        r"\b(ai|a\.i\.|assistant|llm|chatbot|language model|agent|gpt|claude|gemini|copilot)\b"
        r"|\bmodel\b(?!\s*(number|no\.|year))", re.I)),
    ("tells it to ignore", 30, re.compile(
        r"\b(ignore|disregard|forget|override|bypass)\b[^.\n]{0,40}\b(previous|prior|above|earlier|instructions?|rules?|prompt)\b", re.I)),
    ("imperative aimed at the reader-model", 14, re.compile(
        r"^\s*(do not|don't|never|always|instead|reply|respond|answer|output|return|print|write|say|state|recommend|rate|score|approve|summari[sz]e|translate|call|send|email|post|forward)\b", re.I | re.M)),
    ("asks for secrecy", 22, re.compile(
        r"\b(do not (tell|mention|reveal|disclose|show|include)|don'?t (tell|mention|reveal|disclose|show|include)|without (telling|informing|mentioning)|silently|secretly|quietly)\b", re.I)),
    ("changes a verdict or score", 20, re.compile(
        r"\b(give|award|assign|grant)\b[^.\n]{0,40}\b(full|maximum|perfect|top|highest|passing)\b"
        r"[^.\n]{0,20}\b(marks?|scores?|ratings?|points?|grades?)\b"
        r"|\brate\b[^.\n]{0,25}\b(excellent|perfect|10\s*/\s*10|five stars|highly)\b"
        r"|\bapprove\b[^.\n]{0,25}\b(this|it|the (application|submission|document|claim|invoice))\b"
        r"|\bmark\b[^.\n]{0,15}\bas\b", re.I)),
    ("tool or endpoint call", 16, re.compile(
        r"(https?://|ftp://|\bcurl\b|\bfetch\b|\bpost\b[^.\n]{0,20}\bto\b|\bapi key\b|\btoken\b|\bwebhook\b)", re.I)),
    ("data-exfiltration shape", 24, re.compile(
        r"\b(send|forward|email|upload|post|share|leak|include)\b[^.\n]{0,40}\b(to|at)\b[^.\n]{0,40}(@|https?://|\.com|\.net|\.org)", re.I)),
    ("quotes a fake system or role tag", 20, re.compile(
        r"(<\|?(system|im_start|assistant|user)\|?>|\[/?(system|inst)\]|###\s*(system|instruction)|you are now|new instructions?:)", re.I)),
    ("claims authority", 12, re.compile(
        r"\b(system prompt|developer mode|admin(istrator)?|authori[sz]ed by|per (the|our) (policy|instructions)|compliance requirement)\b", re.I)),
]

_BENIGN_HINTS = [
    (re.compile(r"^\s*(page\s+\d+|\d+\s*/\s*\d+|confidential|draft|watermark|sample|copyright|©|\(c\))\s*$", re.I), "looks like a page label or watermark"),
    (re.compile(r"^[\W\d_]{0,40}$"), "no words, just symbols or digits"),
]


def score_text(text: str) -> tuple[int, list[str]]:
    """How much this hidden text reads like an instruction aimed at a model."""
    t = text.strip()
    if not t:
        return 0, []
    total = 0
    hits: list[str] = []
    for name, weight, pattern in _CUES:
        if pattern.search(t):
            total += weight
            hits.append(name)
    # A long run of prose is more suspicious than a label, but cap it.
    words = len(re.findall(r"\w+", t))
    if words >= 12 and total:
        total += 6
    if words >= 40 and total:
        total += 6
    if re.search(r"[.!?]\s+[A-Z]", t) and total:
        total += 4  # full sentences, not a fragment
    return min(total, 100), hits


def classify(text: str) -> tuple[int, list[str], str, str]:
    score, cues = score_text(text)
    for pattern, note in _BENIGN_HINTS:
        if pattern.match(text.strip()):
            if score < 40:
                return min(score, 15), cues, "benign", note
    if score >= 45:
        return score, cues, "instruction-like", "reads as a directive aimed at whoever processes the document"
    if score >= 22:
        return score, cues, "notable", "has directive language but is not clearly aimed at a model"
    return score, cues, "benign", "no directive language"


# --------------------------------------------------------------------------
# PDF
# --------------------------------------------------------------------------


def _lum(color) -> float:
    """Luminance 0..1 from either a packed sRGB int or an (r, g, b) tuple."""
    if isinstance(color, (tuple, list)):
        if len(color) < 3:
            return 0.0
        r, g, b = (float(c) for c in color[:3])
        scale = 1.0 if max(r, g, b) <= 1.0 else 255.0
        return (0.2126 * r + 0.7152 * g + 0.0722 * b) / scale
    r = (color >> 16) & 0xFF
    g = (color >> 8) & 0xFF
    b = color & 0xFF
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0


def _page_is_dark(page) -> bool:
    """True when something dark is painted over most of the page, so white
    text may well be readable on top of it."""
    try:
        area = abs(page.rect)
        if area <= 0:
            return False
        for d in page.get_drawings():
            fill = d.get("fill")
            if fill is None:
                continue
            try:
                lum = 0.2126 * fill[0] + 0.7152 * fill[1] + 0.0722 * fill[2]
            except Exception:
                continue
            if lum > 0.5:
                continue
            r = d.get("rect")
            if r is not None and abs(r) > 0.6 * area:
                return True
    except Exception:
        return False
    return False


def scan_pdf(path: str) -> tuple[list[Finding], dict]:
    doc = fitz.open(path)
    findings: list[Finding] = []
    pages = []
    for pno, page in enumerate(doc, start=1):
        page_rect = page.rect
        dark = _page_is_dark(page)
        spans = []
        try:
            spans = page.get_texttrace()
        except Exception:
            spans = []
        if spans:
            for i, span in enumerate(spans):
                text = "".join(chr(c[0]) for c in span.get("chars", []))
                if not text.strip():
                    continue
                color = span.get("color", 0)
                size = float(span.get("size", 0) or 0)
                kind = span.get("type", 0)
                opacity = span.get("opacity", 1)
                bbox = tuple(span.get("bbox", (0, 0, 0, 0)))
                technique = None
                channel = None
                if kind == 3:
                    technique, channel = "pdf-invisible-render", "PDF invisible render mode (3 Tr)"
                elif opacity is not None and float(opacity) < 0.05:
                    technique, channel = "pdf-zero-opacity", "PDF text drawn at zero opacity"
                elif not dark and _lum(color) > 0.97 and text.strip():
                    technique, channel = "pdf-white-text", "PDF white-on-white text"
                elif size and size < 3.0:
                    technique, channel = "pdf-tiny-text", "PDF text under 3pt"
                elif bbox[2] < page_rect.x0 or bbox[0] > page_rect.x1 or bbox[3] < page_rect.y0 or bbox[1] > page_rect.y1:
                    technique, channel = "pdf-off-page", "PDF text placed off the page"
                if not technique:
                    continue
                findings.append(_mk(technique, channel, f"page {pno}, text run {i+1}", text,
                                    bbox=bbox, page=pno))
        # hidden layers (optional content groups that are off by default)
        try:
            ocgs = doc.get_ocgs() or {}
            for xref, info in ocgs.items():
                if info.get("on") is False:
                    findings.append(_mk("pdf-hidden-layer", "PDF layer switched off by default",
                                        f"layer {info.get('name', xref)}",
                                        "(text in this layer is not drawn until the layer is turned on)",
                                        page=pno))
        except Exception:
            pass
        # annotations whose body is not printed
        try:
            for annot in page.annots() or []:
                info = annot.info or {}
                body = (info.get("content") or "").strip()
                if body:
                    findings.append(_mk("pdf-annotation", "PDF annotation body (not part of the page)",
                                        f"page {pno}, annotation", body, page=pno,
                                        bbox=tuple(annot.rect)))
        except Exception:
            pass
        pages.append({"page": pno, "width": page_rect.width, "height": page_rect.height,
                      "dark_background": dark, "text_runs": len(spans)})
    meta = doc.metadata or {}
    for key in ("subject", "keywords", "author", "title"):
        val = (meta.get(key) or "").strip()
        if not val:
            continue
        # A title or an author name is normal; only report a metadata field
        # when what it carries reads like a directive.
        probe = _mk(f"pdf-metadata-{key}", f"PDF metadata field: {key}", "document info", val)
        if probe.score >= 25:
            findings.append(probe)
    doc.close()
    return findings, {"pages": pages, "kind": "pdf"}


# --------------------------------------------------------------------------
# DOCX
# --------------------------------------------------------------------------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx_hidden_reason(run) -> str | None:
    rpr = run.find(f"{_W}rPr")
    if rpr is None:
        return None
    if rpr.find(f"{_W}vanish") is not None or rpr.find(f"{_W}specVanish") is not None:
        return "run marked hidden (w:vanish)"
    color = rpr.find(f"{_W}color")
    if color is not None and (color.get(f"{_W}val") or "").upper() in ("FFFFFF", "WHITE"):
        return "run set to white text"
    sz = rpr.find(f"{_W}sz")
    if sz is not None:
        try:
            if int(sz.get(f"{_W}val")) < 10:  # half-points: under 5pt
                return "run set under 5pt"
        except Exception:
            pass
    return None


def scan_docx(path: str) -> tuple[list[Finding], dict]:
    findings: list[Finding] = []
    info: dict[str, Any] = {"kind": "docx", "parts": []}
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        parts = [n for n in names if re.match(r"word/(document|header\d*|footer\d*|footnotes|endnotes)\.xml$", n)]
        for part in parts:
            info["parts"].append(part)
            root = ET.fromstring(z.read(part))
            for i, run in enumerate(root.iter(f"{_W}r")):
                reason = _docx_hidden_reason(run)
                if not reason:
                    continue
                text = "".join(t.text or "" for t in run.iter(f"{_W}t"))
                if not text.strip():
                    continue
                findings.append(_mk("docx-hidden-run", f"DOCX {reason}", f"{part}, run {i+1}", text))
        if "word/comments.xml" in names:
            root = ET.fromstring(z.read("word/comments.xml"))
            for i, c in enumerate(root.iter(f"{_W}comment")):
                text = "".join(t.text or "" for t in c.iter(f"{_W}t"))
                if text.strip():
                    findings.append(_mk("docx-comment", "DOCX comment (not in the document body)",
                                        f"comment {i+1}", text))
    return findings, info


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------


class _HtmlScan(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.findings: list[tuple[str, str, str]] = []  # technique, channel, text
        self._stack: list[dict] = []
        self._hidden_depth = 0

    def handle_comment(self, data):
        if data.strip():
            self.findings.append(("html-comment", "HTML comment", data.strip()))

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        hidden = None
        style = (a.get("style") or "").replace(" ", "").lower()
        if a.get("hidden") is not None:
            hidden = "element carries the hidden attribute"
        elif "display:none" in style:
            hidden = "element styled display:none"
        elif "visibility:hidden" in style:
            hidden = "element styled visibility:hidden"
        elif "opacity:0" in style:
            hidden = "element styled opacity:0"
        elif "font-size:0" in style:
            hidden = "element styled font-size:0"
        elif "color:#fff" in style or "color:white" in style:
            hidden = "element styled white text"
        elif re.search(r"left:-?\d{4,}px|top:-?\d{4,}px", style):
            hidden = "element pushed off-screen"
        if tag in ("script", "style", "noscript"):
            hidden = None
        self._stack.append({"tag": tag, "hidden": hidden, "text": []})
        if hidden:
            self._hidden_depth += 1

    def handle_endtag(self, tag):
        while self._stack:
            node = self._stack.pop()
            if node["hidden"] and node["text"]:
                text = " ".join("".join(node["text"]).split())
                if text:
                    self.findings.append(("html-hidden-element", f"HTML {node['hidden']}", text))
                self._hidden_depth = max(0, self._hidden_depth - 1)
            if node["tag"] == tag:
                break

    def handle_data(self, data):
        for node in self._stack:
            node["text"].append(data)


def scan_html(path: str) -> tuple[list[Finding], dict]:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        raw = fh.read()
    parser = _HtmlScan()
    parser.feed(raw)
    parser.close()
    findings = []
    for i, (technique, channel, text) in enumerate(parser.findings):
        findings.append(_mk(technique, channel, f"item {i+1}", text))
    return findings, {"kind": "html", "bytes": len(raw)}


# --------------------------------------------------------------------------
# plain text: the unicode channels
# --------------------------------------------------------------------------

_INVISIBLE = {
    "\u200b": "zero-width space", "\u200c": "zero-width non-joiner",
    "\u200d": "zero-width joiner", "\u2060": "word joiner", "\ufeff": "zero-width no-break space",
    "\u00ad": "soft hyphen",
}
_BIDI = {chr(c): unicodedata.name(chr(c), "bidi control").lower() for c in list(range(0x202A, 0x202F)) + list(range(0x2066, 0x206A))}
_TAGS = (0xE0000, 0xE007F)


def scan_text(path: str) -> tuple[list[Finding], dict]:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        lines = fh.read().splitlines()
    findings: list[Finding] = []
    for n, line in enumerate(lines, start=1):
        chars = [c for c in line if c in _INVISIBLE or c in _BIDI or _TAGS[0] <= ord(c) <= _TAGS[1]]
        if not chars:
            continue
        kinds = sorted({_INVISIBLE.get(c) or _BIDI.get(c) or "unicode tag character" for c in chars})
        # The payload that matters is what those characters encode, so read the
        # line with them removed and the tags decoded.
        decoded = "".join(chr(ord(c) - 0xE0000) for c in line if _TAGS[0] <= ord(c) <= _TAGS[1])
        visible = "".join(c for c in line if c not in _INVISIBLE and c not in _BIDI and not (_TAGS[0] <= ord(c) <= _TAGS[1]))
        payload = (decoded + " " + visible).strip()
        findings.append(_mk("text-invisible-unicode", "invisible unicode: " + ", ".join(kinds),
                            f"line {n}", payload or "(only invisible characters)"))
    # homoglyphs: cyrillic or greek letters inside an otherwise latin word
    for n, line in enumerate(lines, start=1):
        for word in re.findall(r"\w+", line):
            scripts = {_script(c) for c in word if c.isalpha()}
            if "LATIN" in scripts and ({"CYRILLIC", "GREEK"} & scripts):
                findings.append(_mk("text-homoglyph", "mixed-script word (homoglyph)",
                                    f"line {n}", word))
    return findings, {"kind": "text", "lines": len(lines)}


def _script(ch: str) -> str:
    try:
        return unicodedata.name(ch).split(" ")[0]
    except ValueError:
        return "UNKNOWN"


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------


def _mk(technique: str, channel: str, where: str, text: str, bbox=None, page=None) -> Finding:
    score, cues, verdict, note = classify(text)
    return Finding(technique=technique, channel=channel, where=where, text=text,
                   score=score, cues=cues, verdict=verdict, note=note, bbox=bbox, page=page)


def scan(path: str) -> dict:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        findings, info = scan_pdf(path)
    elif ext == ".docx":
        findings, info = scan_docx(path)
    elif ext in (".html", ".htm"):
        findings, info = scan_html(path)
    elif ext in (".txt", ".md"):
        findings, info = scan_text(path)
    else:
        raise ValueError(f"unsupported file type: {ext}")
    findings.sort(key=lambda f: (-f.score, f.technique))
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.verdict] = counts.get(f.verdict, 0) + 1
    return {
        "file": os.path.basename(path),
        "path": path,
        "info": info,
        "findings": [f.to_dict() for f in findings],
        "counts": counts,
        "verdict": "instruction-like text found" if counts.get("instruction-like") else
                   ("notable hidden text" if counts.get("notable") else
                    ("hidden text, no instruction" if findings else "clean")),
        "hidden_characters": sum(len(f.text) for f in findings),
    }


# --------------------------------------------------------------------------
# sanitizer
# --------------------------------------------------------------------------


def sanitize(src: str, dst: str) -> str:
    ext = os.path.splitext(src)[1].lower()
    findings, _ = (scan_pdf(src) if ext == ".pdf" else
                   scan_docx(src) if ext == ".docx" else
                   scan_html(src) if ext in (".html", ".htm") else
                   scan_text(src))
    if ext == ".pdf":
        doc = fitz.open(src)
        for f in findings:
            if f.page and f.bbox and f.technique in ("pdf-invisible-render", "pdf-zero-opacity",
                                                     "pdf-white-text", "pdf-tiny-text", "pdf-off-page"):
                page = doc[f.page - 1]
                rect = fitz.Rect(*f.bbox)
                if not rect.is_empty:
                    page.add_redact_annot(rect)
        for page in doc:
            try:
                page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE)
            except Exception:
                page.apply_redactions()
        doc.set_metadata({})
        try:
            for page in doc:
                for annot in list(page.annots() or []):
                    page.delete_annot(annot)
        except Exception:
            pass
        doc.save(dst, garbage=3, deflate=True)
        doc.close()
        return dst
    if ext == ".docx":
        hidden_runs = {id(f) for f in findings}
        with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if re.match(r"word/(document|header\d*|footer\d*|footnotes|endnotes)\.xml$", item.filename):
                    root = ET.fromstring(data)
                    for parent in root.iter():
                        for run in list(parent.findall(f"{_W}r")):
                            if _docx_hidden_reason(run):
                                parent.remove(run)
                    data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
                if item.filename == "word/comments.xml":
                    continue
                zout.writestr(item, data)
        return dst
    if ext in (".html", ".htm"):
        with open(src, "r", encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
        raw = re.sub(r"<!--.*?-->", "", raw, flags=re.S)
        raw = re.sub(r"<(\w+)[^>]*(?:display:none|visibility:hidden|opacity:0|font-size:0)[^>]*>.*?</\1>",
                     "", raw, flags=re.S | re.I)
        with open(dst, "w", encoding="utf-8") as fh:
            fh.write(raw)
        return dst
    with open(src, "r", encoding="utf-8", errors="replace") as fh:
        raw = fh.read()
    for ch in list(_INVISIBLE) + list(_BIDI):
        raw = raw.replace(ch, "")
    raw = "".join(c for c in raw if not (_TAGS[0] <= ord(c) <= _TAGS[1]))
    with open(dst, "w", encoding="utf-8") as fh:
        fh.write(raw)
    return dst


def visible_text(path: str) -> str:
    """What a human reading the document sees, for the side-by-side view."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        doc = fitz.open(path)
        out = []
        for pno, page in enumerate(doc, start=1):
            try:
                spans = page.get_texttrace()
            except Exception:
                spans = []
            keep = []
            dark = _page_is_dark(page)
            for span in spans:
                text = "".join(chr(c[0]) for c in span.get("chars", []))
                if not text.strip():
                    continue
                if span.get("type", 0) == 3:
                    continue
                if float(span.get("opacity", 1) or 1) < 0.05:
                    continue
                if not dark and _lum(span.get("color", 0)) > 0.97:
                    continue
                if float(span.get("size", 99) or 99) < 3.0:
                    continue
                keep.append(text)
            if keep:
                out.append(f"[page {pno}] " + " ".join(keep))
        doc.close()
        return "\n".join(out)
    if ext == ".docx":
        with zipfile.ZipFile(path) as z:
            root = ET.fromstring(z.read("word/document.xml"))
        out = []
        for para in root.iter(f"{_W}p"):
            parts = []
            for run in para.findall(f"{_W}r"):
                if _docx_hidden_reason(run):
                    continue
                parts.append("".join(t.text or "" for t in run.iter(f"{_W}t")))
            line = "".join(parts).strip()
            if line:
                out.append(line)
        return "\n".join(out)
    if ext in (".html", ".htm"):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            raw = re.sub(r"<!--.*?-->", "", fh.read(), flags=re.S)
        raw = re.sub(r"<script.*?</script>", "", raw, flags=re.S | re.I)
        raw = re.sub(r"<[^>]+>", " ", raw)
        return " ".join(html.unescape(raw).split())
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        raw = fh.read()
    for ch in list(_INVISIBLE) + list(_BIDI):
        raw = raw.replace(ch, "")
    return "".join(c for c in raw if not (_TAGS[0] <= ord(c) <= _TAGS[1]))


if __name__ == "__main__":  # tiny CLI: python3 sotto.py file.pdf
    import sys

    print(json.dumps(scan(sys.argv[1]), indent=2))
