"""Collect a finished run: one results file, Table I and the checksums of every result file.

``--results`` holds one folder per campaign or lab run, each with the CSV
files of its experiments. The script runs the report in every folder, joins
the reports in ``RESULTS.md``, writes Table I (violating runs of every guard
against every adversary that is a test of it) as ``table1.md`` and
``table1.tex``, and lists the SHA-256 checksum of every CSV file in
``SHA256SUMS`` together with the code revision in ``revision.txt`` if present.

Example:
    python analysis/collect.py --results results
"""

from __future__ import annotations

import argparse
import csv
import hashlib
from collections import defaultdict
from pathlib import Path

from report import UNDEFENDED, read, upper_bound, verdicts

GUARD_NAMES = {
    "joint-gate": "Joint gate", "additive-ledger": "Exact additive ledger",
    "declared-ledger": "Declared-charge ledger", "isolated-cap": "Isolated pricing",
    "current-state-cap": "Cap on the current state", "change-counter": "Change counter",
    "per-action-rules": "Per-action rules", "no-failure-gate": "Gate without failure scenarios",
    UNDEFENDED: "No admission control",
}


def table_one(folders: list[Path]) -> tuple[list[str], list[str]]:
    """Table I as Markdown lines and as LaTeX lines."""
    cells: dict = defaultdict(lambda: [0, 0])
    tests = set()
    rows = [dict(r, folder=str(folder)) for folder in folders for r in read(folder, "safety_under_attack")]
    setting = lambda r: (r["folder"], r["failure_depth"], r["adversary"], r["budget"], r["weight_service"])
    for r in rows:
        if r["guard"] == UNDEFENDED and r["violated"] == "1":
            tests.add(setting(r))
    for r in rows:
        if setting(r) in tests:
            cell = cells[(r["guard"], r["adversary"])]
            cell[0] += int(r["violated"])
            cell[1] += 1
    adversaries = sorted({adversary for _, adversary in cells})
    guards = [g for g in GUARD_NAMES if any(guard == g for guard, _ in cells)]
    head = "| Guard | " + " | ".join(adversaries) + " | All | 95% upper bound |"
    markdown = [head, "| --- |" + " --- |" * (len(adversaries) + 2)]
    latex = ["\\begin{tabular}{l" + "r" * (len(adversaries) + 1) + "}", "\\toprule",
             "Guard & " + " & ".join(a.replace("-", " ") for a in adversaries) + " & All \\\\", "\\midrule"]
    for guard in guards:
        bad = [cells[(guard, a)][0] for a in adversaries]
        runs = [cells[(guard, a)][1] for a in adversaries]
        entries = [f"{b}/{n}" if n else "" for b, n in zip(bad, runs)]
        bound = f"{100 * upper_bound(sum(bad), sum(runs)):.2f}%" if sum(runs) else ""
        markdown.append(f"| {GUARD_NAMES[guard]} | " + " | ".join(entries)
                        + f" | {sum(bad)}/{sum(runs)} | {bound} |")
        latex.append(f"{GUARD_NAMES[guard]} & " + " & ".join(entries) + f" & {sum(bad)}/{sum(runs)} \\\\")
    latex += ["\\bottomrule", "\\end{tabular}"]
    note = (f"\nViolating runs over runs, counted over the {len(tests)} attack settings that break the budget "
            "or a protected unit with no admission control.")
    return markdown + [note], latex


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--fastest-stage", type=float, default=120.0,
                        help="run time of the fastest slow verifier stage, in seconds")
    args = parser.parse_args()

    folders = sorted({path.parent for path in args.results.rglob("*.csv")
                      if "replay" not in path.parts and "events" not in path.parts})
    lines = ["# Results", ""]
    failed = 0
    for folder in folders:
        table = verdicts(folder, args.fastest_stage)
        if not table:
            continue
        lines += [f"## {folder.relative_to(args.results) if folder != args.results else folder.name}", "",
                  "| Check | Verdict | Evidence |", "| --- | --- | --- |"]
        lines += [f"| {name} | {verdict} | {evidence} |" for name, verdict, evidence in table]
        lines.append("")
        failed += sum(verdict != "pass" for _, verdict, _ in table)
    markdown, latex = table_one(folders)
    if len(markdown) > 3:
        lines += ["## Table I", ""] + markdown + [""]
        (args.results / "table1.md").write_text("\n".join(markdown) + "\n")
        (args.results / "table1.tex").write_text("\n".join(latex) + "\n")
    for replay in sorted(args.results.rglob("replay.md")):
        lines += [f"## Replay check, {replay.parent.relative_to(args.results)}", "", replay.read_text()]
    revision = args.results / "revision.txt"
    if revision.exists():
        lines += ["## Code revision", "", revision.read_text().strip(), ""]
    (args.results / "RESULTS.md").write_text("\n".join(lines) + "\n")

    sums = []
    for path in sorted(args.results.rglob("*.csv")):
        sums.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(args.results)}")
    (args.results / "SHA256SUMS").write_text("\n".join(sums) + "\n")
    with (args.results / "SHA256SUMS").open() as handle:
        count = sum(1 for _ in csv.reader(handle))
    print(f"{len(folders)} folders, {count} result files, {failed} checks that did not pass")
    print(f"written: {args.results / 'RESULTS.md'}, table1.md, table1.tex, SHA256SUMS")
    raise SystemExit(int(failed > 0))


if __name__ == "__main__":
    main()
