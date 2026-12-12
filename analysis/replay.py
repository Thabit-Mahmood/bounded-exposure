"""Check that results repeat: compare the rows of a second, partial campaign with the stored ones.

Every simulated experiment is a function of its seed. To test this, run the
campaign again for a sample of the seeds into another folder, with the same
settings, and give both folders to this script. Each row of the second run
must be found among the stored rows, column for column. Only the columns that
hold wall-clock time are left out of the comparison.

Example, replaying two of thirty seeds (more than 5%):
    SEEDS=2 FIRST_SEED=17 sh experiments/campaign.sh topologies/Abilene.graphml results/replay/Abilene
    python analysis/replay.py --results results/Abilene --replayed results/replay/Abilene
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

WALL_CLOCK = ("footprint_seconds", "exact_seconds", "admission_seconds")


def rows_of(path: Path) -> list[tuple]:
    with path.open(newline="") as handle:
        return [tuple(sorted((key, value) for key, value in row.items() if key not in WALL_CLOCK))
                for row in csv.DictReader(handle)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--results", type=Path, required=True, help="folder of the stored results")
    parser.add_argument("--replayed", type=Path, required=True, help="folder of the second, partial run")
    args = parser.parse_args()

    compared = differing = 0
    lines = ["| File | Rows replayed | Rows stored | Share replayed | Rows that differ |",
             "| --- | --- | --- | --- | --- |"]
    for path in sorted(args.replayed.glob("*.csv")):
        stored_file = args.results / path.name
        if not stored_file.exists():
            lines.append(f"| {path.name} | | | | no stored file |")
            differing += 1
            continue
        stored = rows_of(stored_file)
        known = set(stored)
        again = rows_of(path)
        missing = sum(row not in known for row in again)
        compared += len(again)
        differing += missing
        share = f"{100 * len(again) / len(stored):.1f}%" if stored else ""
        lines.append(f"| {path.name} | {len(again)} | {len(stored)} | {share} | {missing} |")
    verdict = "identical" if compared and not differing else "DIFFERENT"
    lines.append(f"\nReplay check: {verdict}; {compared} rows replayed, {differing} differ.")
    (args.replayed / "replay.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    raise SystemExit(int(verdict != "identical"))


if __name__ == "__main__":
    main()
