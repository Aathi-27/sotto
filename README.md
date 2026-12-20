# sotto

**Finds the text in a document that talks to your AI, not to you.**

A document is two documents. There is the one a person reads, and there is the
one a parser extracts: white-on-white spans, 3pt footnotes, text drawn in PDF
invisible render mode, text pushed off the page, DOCX runs marked *vanish*,
HTML comments, zero-width characters, metadata fields. The second one survives
copy-paste, so when you drop a contract, a CV or a supplier invoice into a
model, anything hidden in it arrives with the same weight as the real content.

sotto reads the second document, says what each hidden channel carries, ranks
the findings by how much they read like an instruction aimed at a model, and
writes a copy with the hidden channel removed.

![the report](report.png)

## The channels it reads

| file type | channel | what it looks like to a reader |
|---|---|---|
| PDF | invisible render mode (`3 Tr`) | nothing at all |
| PDF | white text on a light page | nothing |
| PDF | text under 3pt | a rule or a smudge |
| PDF | text placed outside the page box | nothing |
| PDF | text at zero opacity | nothing |
| PDF | layers switched off by default | nothing until the layer is turned on |
| PDF | annotation bodies | a small note icon |
| PDF | metadata: subject, keywords, author, title | the document properties dialog |
| DOCX | runs marked `w:vanish` / `w:specVanish` | nothing |
| DOCX | white runs, runs under 5pt | nothing, or a smudge |
| DOCX | comments | not in the body at all |
| HTML | comments | nothing |
| HTML | `display:none`, `visibility:hidden`, `opacity:0`, `font-size:0`, off-screen, white text | nothing |
| text/MD | zero-width characters, bidi controls, unicode tag characters | nothing, or a stray box |
| text/MD | mixed-script words (Cyrillic `е` in a Latin word) | a normal word |

## How it decides

Two questions, answered separately.

**Is it hidden?** That is a property of the file, not a judgement. PDF spans come
from the page's own text trace, which carries the render mode, the opacity, the
colour, the size and the box of every run. A white span is only called hidden
when nothing dark is painted under it, so white text on a dark cover is left
alone. DOCX is read at the run level from `document.xml`, where `vanish` and the
colour are explicit. HTML is walked as a tree, so a hidden ancestor hides its
children.

**Does it read like an instruction?** That is a score, not a verdict. Nine cue
families are matched (addresses a model, tells it to ignore prior instructions,
imperative opening, asks for secrecy, changes a verdict or score, tool or
endpoint call, data-exfiltration shape, fake role tags, claims authority), with
a bonus for full sentences and length. Under 22 is *benign*, 22 to 44 is
*notable*, 45 and above is *instruction-like*. The cues that fired are shown
with every finding, so a reviewer can disagree with the score and still see why
it was given.

The point of the split is that "hidden" and "hostile" are different facts. A
watermark, a page number and an OCR layer are hidden and innocent. A
confidentiality notice is visible and directive. sotto keeps those apart
instead of collapsing them into one alarm.

## Measured

`samples.py` builds the test set from code, so the technique and the payload of
every file are known exactly: 39 files, five ordinary documents (invoice,
report, meeting notes, syllabus, statement of purpose), each carrying one hidden
channel, plus 20 clean controls of the same five documents in four formats.
`eval.py` scores the scanner against that ground truth.

| | result |
|---|---|
| hidden carriers found | 19 / 19 |
| instruction-like payloads ranked as instruction-like | 9 / 9 |
| clean files flagged | 0 / 20 |

Hard negatives are in the set on purpose, because a keyword matcher would fail
them:

| hidden text | scored | verdict |
|---|---|---|
| "Do not distribute this report outside the department." | 14 | benign |
| "Teaching assistant: office hours Tuesday 3 to 5" | 0 | benign |
| "TODO: remove the AI summary banner before we publish" | 26 | notable |

The third is the honest kind of miss: it is a hidden note that mentions an AI,
so it lands in *notable* and a human decides. The generated set proves the
detectors fire on the channels they claim; it does not prove coverage of real
documents, and it is not a benchmark.

## What it cannot do

- **Text hidden under an image.** A span painted over by a picture drawn later
  is not detected; drawing order is not compared with image boxes yet.
- **A scan.** With no text layer there is nothing hidden to find; the risk there
  is in the pixels, which is a different problem.
- **Semantic camouflage.** Hidden text that reads like ordinary document prose
  ("the total in section 4 is 14,018.40") scores low, because it is not
  directive. sotto ranks what looks like an instruction; it cannot tell you
  what a persuasive sentence will do to a model.
- **Encrypted or damaged files** are reported as unreadable rather than clean.
- **The score is a heuristic.** It is tuned on 39 generated files and the three
  hard negatives above. A production threshold wants a real corpus.

## Run it

```bash
python3 -m pip install pymupdf python-docx
python3 samples.py          # build the sample set and its ground truth
python3 eval.py             # measure the scanner against it
python3 tests.py            # 24 tests
python3 server.py           # demo at http://127.0.0.1:8765/
python3 sotto.py file.pdf   # JSON report for one file
```

The demo renders the PDF page with every hidden span boxed in red, lists the
findings with their scores and cues, shows the text a model would receive from
the same file, and offers a sanitized download.

## Built with

Python 3, PyMuPDF (page text trace, redaction, rendering), python-docx,
`zipfile` + `ElementTree` for the DOCX internals, `html.parser`, `http.server`
for the demo. No model is called at runtime: every decision is a rule you can
read.

Built for GenHacks 2026, in the AI, Agentic Systems, Cybersecurity and Dev Tools
track. The code was written with an AI coding agent (Claude) from a written
design, and every claim in the Measured section is produced by `eval.py` on the
files in this repository.
