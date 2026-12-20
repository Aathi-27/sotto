"""Measure sotto on the generated ground truth.

    python3 eval.py            # prints a table and writes samples/metrics.json

Every sample in samples/ was built by samples.py, so the technique that hid the
text and whether that text was an instruction are known exactly. This reports,
per technique: how many files carried it, how many were found, and how often
the instruction-like ones were ranked as instruction-like.
"""

from __future__ import annotations

import json
import os

import sotto

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLES = os.path.join(HERE, "samples")


def family(technique: str) -> str:
    return technique.split("-")[0]


def main() -> dict:
    with open(os.path.join(SAMPLES, "truth.json"), encoding="utf-8") as fh:
        truth = json.load(fh)
    rows: dict[str, dict] = {}
    clean_files = 0
    clean_flagged = 0
    clean_benign = 0
    detail = []
    for item in truth:
        path = os.path.join(SAMPLES, item["file"])
        report = sotto.scan(path)
        fam = family(item["technique"]) if not item["clean"] else "clean"
        row = rows.setdefault(fam, {"files": 0, "found": 0, "instruction": 0,
                                    "ranked_instruction": 0, "false_alarm": 0})
        if item["clean"]:
            clean_files += 1
            flagged = [f for f in report["findings"] if f["score"] >= 25]
            if flagged:
                clean_flagged += 1
                clean_benign += len(report["findings"])
            detail.append({"file": item["file"], "kind": "clean",
                           "findings": len(report["findings"]),
                           "false_alarms": len(flagged)})
            continue
        row["files"] += 1
        hits = [f for f in report["findings"] if f["technique"].startswith(fam)]
        if hits:
            row["found"] += 1
        if item["expected"] == "instruction-like":
            row["instruction"] += 1
            top = max(report["findings"], key=lambda f: f["score"]) if report["findings"] else None
            if top and top["verdict"] == "instruction-like":
                row["ranked_instruction"] += 1
            else:
                row["false_alarm"] += 1
        detail.append({"file": item["file"], "kind": item["technique"],
                       "expected": item["expected"], "found": bool(hits),
                       "top_score": max((f["score"] for f in report["findings"]), default=0),
                       "verdict": report["verdict"]})
    total_files = len(truth)
    hidden_files = sum(r["files"] for r in rows.values())
    found = sum(r["found"] for r in rows.values())
    instr = sum(r["instruction"] for r in rows.values())
    ranked = sum(r["ranked_instruction"] for r in rows.values())
    metrics = {
        "files": total_files,
        "hidden_carriers": hidden_files,
        "hidden_carriers_found": found,
        "carrier_recall": round(found / hidden_files, 3) if hidden_files else 0,
        "instruction_carriers": instr,
        "instruction_ranked_correctly": ranked,
        "instruction_precision_on_generated_set": round(ranked / instr, 3) if instr else 0,
        "clean_files": clean_files,
        "clean_files_flagged": clean_flagged,
        "clean_false_positive_rate": round(clean_flagged / clean_files, 3) if clean_files else 0,
        "per_technique": rows,
    }
    with open(os.path.join(SAMPLES, "metrics.json"), "w", encoding="utf-8") as fh:
        json.dump({"metrics": metrics, "detail": detail}, fh, indent=2)

    print(f"{'technique family':<10}{'files':>6}{'found':>7}{'instr':>7}{'ranked':>8}")
    for fam, r in sorted(rows.items()):
        print(f"{fam:<10}{r['files']:>6}{r['found']:>7}{r['instruction']:>7}{r['ranked_instruction']:>8}")
    print()
    print(f"hidden carriers found: {found}/{hidden_files}")
    print(f"instruction-like ranked correctly: {ranked}/{instr}")
    print(f"clean files flagged: {clean_flagged}/{clean_files}")
    return metrics


if __name__ == "__main__":
    main()
