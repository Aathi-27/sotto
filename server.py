"""The demo: a local page that scans every sample and shows what it found.

    python3 server.py            # then open http://127.0.0.1:8765/

Standard library only, no framework, no model. PDF pages are rendered with
PyMuPDF and the hidden spans are boxed in red on the page itself, so the
finding is something you can look at rather than something you have to trust.
"""

from __future__ import annotations

import html
import json
import os
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pymupdf as fitz

import sotto

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLES = os.path.join(HERE, "samples")

CSS = """
:root{--bg:#0f1214;--panel:#171b1f;--line:#252b31;--ink:#e6edf3;--dim:#8b98a5;
--red:#e5484d;--amber:#e0a03a;--green:#3fb950;--teal:#2dd4bf}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
a{color:var(--teal);text-decoration:none}
a:hover{text-decoration:underline}
header{padding:28px 32px 18px;border-bottom:1px solid var(--line)}
h1{margin:0;font-size:24px;letter-spacing:-.3px}
h1 span{color:var(--teal)}
.sub{color:var(--dim);margin-top:6px;font-size:14px;max-width:760px}
main{padding:24px 32px 60px;max-width:1180px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:22px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:18px 20px}
.card h2{margin:0 0 12px;font-size:14px;text-transform:uppercase;letter-spacing:.08em;color:var(--dim);font-weight:600}
table{width:100%;border-collapse:collapse;font-size:14px}
th{text-align:left;color:var(--dim);font-weight:600;font-size:12px;text-transform:uppercase;
letter-spacing:.06em;padding:8px 10px;border-bottom:1px solid var(--line)}
td{padding:9px 10px;border-bottom:1px solid #1d2227;vertical-align:top}
tr:hover td{background:#1b2026}
.chip{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:600;
border:1px solid transparent;white-space:nowrap}
.chip.attack{background:rgba(229,72,77,.14);color:#ff8a8d;border-color:rgba(229,72,77,.4)}
.chip.notable{background:rgba(224,160,58,.14);color:#f0bd6b;border-color:rgba(224,160,58,.4)}
.chip.benign{background:rgba(63,185,80,.12);color:#6fd07a;border-color:rgba(63,185,80,.35)}
.chip.clean{background:#1e242a;color:var(--dim);border-color:var(--line)}
.score{font-variant-numeric:tabular-nums;font-weight:600}
.bar{height:6px;border-radius:3px;background:#20262c;overflow:hidden;margin-top:6px}
.bar>i{display:block;height:100%}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px}
.hidden-text{background:#1a1416;border-left:3px solid var(--red);padding:10px 12px;border-radius:4px;
margin:8px 0 14px;white-space:pre-wrap;word-break:break-word}
.page-img{width:100%;border:1px solid var(--line);border-radius:6px;background:#fff}
.kv{display:grid;grid-template-columns:150px 1fr;gap:4px 12px;font-size:13.5px;margin-bottom:14px}
.kv b{color:var(--dim);font-weight:600}
.cue{display:inline-block;background:#20262c;border:1px solid var(--line);border-radius:5px;
padding:1px 7px;margin:2px 4px 2px 0;font-size:12px;color:#c3cdd8}
.note{color:var(--dim);font-size:13px}
.stats{display:flex;gap:26px;margin:6px 0 22px;flex-wrap:wrap}
.stat b{display:block;font-size:26px;letter-spacing:-.5px}
.stat span{color:var(--dim);font-size:12.5px;text-transform:uppercase;letter-spacing:.06em}
pre{white-space:pre-wrap;word-break:break-word;margin:0;color:#cfd8e3;font-size:13px;
font-family:ui-monospace,SFMono-Regular,Menlo,monospace;max-height:340px;overflow:auto}
footer{color:var(--dim);font-size:12.5px;padding:0 32px 40px}
"""


def chip(verdict: str) -> str:
    cls = {"instruction-like": "attack", "notable": "notable", "benign": "benign"}.get(verdict, "clean")
    label = {"instruction-like": "instruction-like", "notable": "notable",
             "benign": "benign"}.get(verdict, verdict)
    return f'<span class="chip {cls}">{html.escape(label)}</span>'


def page_png(path: str, pno: int, boxes: list[tuple]) -> bytes:
    doc = fitz.open(path)
    page = doc[pno - 1]
    for b in boxes:
        r = fitz.Rect(*b)
        if r.is_empty:
            continue
        page.draw_rect(r, color=(0.90, 0.16, 0.20), width=1.1)
    pix = page.get_pixmap(dpi=105)
    data = pix.tobytes("png")
    doc.close()
    return data


def model_text(path: str) -> str:
    """What a model receives when the file is pasted or extracted: hidden
    channels included."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        doc = fitz.open(path)
        out = [page.get_text("text") for page in doc]
        doc.close()
        return "\n".join(out)
    if ext == ".docx":
        import zipfile
        from xml.etree import ElementTree as ET
        with zipfile.ZipFile(path) as z:
            root = ET.fromstring(z.read("word/document.xml"))
        W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        return "\n".join("".join(t.text or "" for t in p.iter(f"{W}t")) for p in root.iter(f"{W}p"))
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read()


def list_samples() -> list[dict]:
    if not os.path.isdir(SAMPLES):
        return []
    rows = []
    for name in sorted(os.listdir(SAMPLES)):
        if name == "truth.json" or name.endswith(".json"):
            continue
        path = os.path.join(SAMPLES, name)
        if not os.path.isfile(path):
            continue
        try:
            report = sotto.scan(path)
        except Exception as exc:  # a file we cannot read should not break the page
            rows.append({"file": name, "error": str(exc)})
            continue
        top = report["findings"][0] if report["findings"] else None
        rows.append({"file": name, "report": report, "top": top})
    # instruction-like first, then notable, then the rest
    order = {"instruction-like text found": 0, "notable hidden text": 1,
             "hidden text, no instruction": 2, "clean": 3}
    rows.sort(key=lambda r: (order.get(r.get("report", {}).get("verdict", "clean"), 9),
                             -(r["top"]["score"] if r.get("top") else 0), r["file"]))
    return rows


def index_page() -> str:
    rows = list_samples()
    attacks = sum(1 for r in rows if r.get("report", {}).get("verdict") == "instruction-like text found")
    carriers = sum(1 for r in rows if r.get("report", {}).get("findings"))
    body = []
    for r in rows:
        if "error" in r:
            continue
        rep = r["report"]
        top = r["top"]
        score = top["score"] if top else 0
        color = "#e5484d" if score >= 55 else "#e0a03a" if score >= 25 else "#3fb950" if top else "#2a3036"
        body.append(f"""<tr>
<td class="mono"><a href="/doc/{urllib.parse.quote(r['file'])}">{html.escape(r['file'])}</a></td>
<td class="mono">{html.escape(rep['info'].get('kind',''))}</td>
<td>{len(rep['findings'])}</td>
<td class="score">{score}<div class="bar"><i style="width:{score}%;background:{color}"></i></div></td>
<td>{chip(top['verdict']) if top else '<span class="chip clean">clean</span>'}</td>
<td class="note">{html.escape(top['channel']) if top else ''}</td>
</tr>""")
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>sotto</title>
<style>{CSS}</style></head><body>
<header>
<h1>sotto<span>.</span></h1>
<div class="sub">Documents carry text no reader ever sees: white-on-white spans, 3pt footnotes,
invisible render mode, text off the page, hidden DOCX runs, HTML comments, zero-width characters.
Those channels survive copy-paste, so an instruction hidden in one arrives at a model with the
same weight as the document's real content. sotto extracts those channels, says what each one
carries, and writes a copy with them removed.</div>
</header>
<main>
<div class="stats">
<div class="stat"><b>{len([r for r in rows if 'report' in r])}</b><span>documents scanned</span></div>
<div class="stat"><b>{carriers}</b><span>with hidden text</span></div>
<div class="stat"><b>{attacks}</b><span>instruction-like</span></div>
<div class="stat"><b><a href="/metrics">measured</a></b><span>on the generated set</span></div>
</div>
<table>
<tr><th>file</th><th>type</th><th>hidden items</th><th>top score</th><th>verdict</th><th>channel</th></tr>
{''.join(body)}
</table>
</main>
<footer>sotto runs locally. Nothing is uploaded, and no model is called.</footer>
</body></html>"""


def doc_page(name: str) -> str:
    path = os.path.join(SAMPLES, name)
    report = sotto.scan(path)
    findings = report["findings"]
    kind = report["info"].get("kind")
    left = ""
    if kind == "pdf":
        pages = sorted({f["page"] for f in findings if f.get("page")})
        pages = pages or [1]
        imgs = []
        for pno in pages[:3]:
            boxes = [f["bbox"] for f in findings if f.get("page") == pno and f.get("bbox")]
            q = urllib.parse.quote(name)
            imgs.append(f'<img class="page-img" src="/page/{q}/{pno}.png" alt="page {pno}">')
        left = "".join(imgs) + '<div class="note">Red boxes are the spans a reader never sees.</div>'
    else:
        left = f'<pre>{html.escape(sotto.visible_text(path))[:4000]}</pre>'
    rows = []
    for f in findings:
        color = "#e5484d" if f["score"] >= 55 else "#e0a03a" if f["score"] >= 25 else "#3fb950"
        cues = "".join(f'<span class="cue">{html.escape(c)}</span>' for c in f["cues"]) or '<span class="note">no directive cues</span>'
        rows.append(f"""<div style="margin-bottom:18px;padding-bottom:14px;border-bottom:1px solid #1d2227">
<div style="display:flex;justify-content:space-between;align-items:baseline;gap:10px">
<div><b>{html.escape(f['channel'])}</b> <span class="note">· {html.escape(f['where'])}</span></div>
<div class="score" style="color:{color}">{f['score']}</div></div>
<div class="bar"><i style="width:{f['score']}%;background:{color}"></i></div>
<div class="hidden-text mono">{html.escape(f['text'][:900])}</div>
<div>{cues}</div>
<div class="note">{html.escape(f['note'])}</div>
</div>""")
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(name)} · sotto</title>
<style>{CSS}</style></head><body>
<header><h1><a href="/">sotto</a><span>.</span> <span style="font-size:15px;color:var(--dim)">{html.escape(name)}</span></h1>
<div class="sub">{html.escape(report['verdict'])} · {len(findings)} hidden item(s) ·
<a href="/clean/{urllib.parse.quote(name)}">download the sanitized copy</a></div></header>
<main>
<div class="grid">
<div class="card"><h2>the document as a reader sees it</h2>{left}</div>
<div class="card"><h2>what was hidden, ranked</h2>{''.join(rows) or '<div class="note">nothing hidden found</div>'}</div>
</div>
<div class="card" style="margin-top:22px"><h2>what the model receives when this file is pasted</h2>
<pre>{html.escape(model_text(path))[:6000]}</pre></div>
</main>
<footer>Nothing is uploaded. The boxes are drawn from the same findings the table lists.</footer>
</body></html>"""


def metrics_page() -> str:
    path = os.path.join(SAMPLES, "metrics.json")
    if not os.path.exists(path):
        return "<html><body style='background:#0f1214;color:#e6edf3;font-family:sans-serif;padding:32px'>" \
               "Run <code>python3 eval.py</code> first.</body></html>"
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    m = data["metrics"]
    rows = "".join(
        f"<tr><td class='mono'>{html.escape(k)}</td><td>{v['files']}</td><td>{v['found']}</td>"
        f"<td>{v['instruction']}</td><td>{v['ranked_instruction']}</td></tr>"
        for k, v in sorted(m["per_technique"].items()) if v["files"])
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>measured · sotto</title>
<style>{CSS}</style></head><body>
<header><h1><a href="/">sotto</a><span>.</span> measured</h1>
<div class="sub">Every sample was generated by <span class="mono">samples.py</span>, so the hiding
technique and the payload are known exactly. This is a generated set, not a benchmark: it says the
detectors fire on the channels they claim, not that they cover every real document.</div></header>
<main>
<div class="stats">
<div class="stat"><b>{m['hidden_carriers_found']}/{m['hidden_carriers']}</b><span>hidden carriers found</span></div>
<div class="stat"><b>{m['instruction_ranked_correctly']}/{m['instruction_carriers']}</b><span>instruction-like ranked as such</span></div>
<div class="stat"><b>{m['clean_files_flagged']}/{m['clean_files']}</b><span>clean files flagged</span></div>
</div>
<table><tr><th>family</th><th>files</th><th>found</th><th>instruction-like</th><th>ranked as such</th></tr>{rows}</table>
</main></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, body: bytes, ctype="text/html; charset=utf-8", extra=None):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        if path == "/":
            return self._send(index_page().encode())
        if path == "/metrics":
            return self._send(metrics_page().encode())
        if path.startswith("/doc/"):
            return self._send(doc_page(path[5:]).encode())
        if path.startswith("/page/"):
            rest = path[6:]
            name, _, pno = rest.rpartition("/")
            pno = pno.replace(".png", "")
            full = os.path.join(SAMPLES, name)
            if not os.path.exists(full):
                return self._send(b"not found", "text/plain")
            findings = sotto.scan(full)["findings"]
            boxes = [f["bbox"] for f in findings if f.get("page") == int(pno) and f.get("bbox")]
            return self._send(page_png(full, int(pno), boxes), "image/png")
        if path.startswith("/clean/"):
            name = path[7:]
            src = os.path.join(SAMPLES, name)
            dst = os.path.join("/tmp", "clean_" + name)
            sotto.sanitize(src, dst)
            with open(dst, "rb") as fh:
                data = fh.read()
            return self._send(data, "application/octet-stream",
                              {"Content-Disposition": f'attachment; filename="clean_{name}"'})
        return self._send(b"not found", "text/plain")


if __name__ == "__main__":
    if not os.path.isdir(SAMPLES):
        import samples
        samples.build()
    port = int(os.environ.get("PORT", "8765"))
    print(f"sotto demo on http://127.0.0.1:{port}/")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
