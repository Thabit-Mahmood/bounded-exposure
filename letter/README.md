# Results of the letter

This folder holds the result files behind every figure, table and number of
the letter "Bounded-Exposure Auto-Remediation: A Speed-Safety Law for
Unverified AI Agents in Networks", and the script that draws its figures.

| Path | Contents |
| --- | --- |
| `results/simulation/Abilene-k2/` | Simulated-time experiments on Abilene (11 routers, up to two failed links), 20 seeds |
| `results/simulation/Deltacom-k1/` | The same experiments on Deltacom (113 routers, one failed link), 20 seeds |
| `results/simulation/real_agents_hosted.csv` | The 1,200 runs of the language-model agent |
| `results/simulation/replay/` | The replay check: a sample of the seeds, run a second time |
| `results/simulation/RESULTS.md` | One verdict per hypothesis, with its evidence |
| `results/simulation/revision.txt` | The revision of this repository that produced the simulated results |
| `results/lab/` | The experiments on the 11-router lab, with one verdict per hypothesis in `summary.md` |
| `results/llm_usage_2026-12-14.csv` | Requests, tokens and cost of the language-model study |
| `figures.py` | Draws every figure panel from these files |
| `supplement.pdf` | The supplementary material of the letter: full proofs, the nine admission rules compared, and the speed law on Deltacom |

## Where each item of the letter comes from

| Item | Result file | Produced by |
| --- | --- | --- |
| Table I | `results/simulation/table1.tex`, from `safety_under_attack.csv` of both graphs | `experiments/safety_under_attack.py`, `analysis/collect.py` |
| Fig. 1(b) | `results/lab/events/attack-joint-gate-splitter-3.jsonl` | `lab/run.py attack --events` |
| Fig. 2(a) and the figure of the supplementary material | `speed_law.csv` of each graph | `experiments/speed_law.py` |
| Fig. 2(b) | `results/simulation/Abilene-k2/frontier.csv` | `experiments/frontier.py` |
| Fig. 2(c) | `results/simulation/real_agents_hosted.csv` | `experiments/real_agents.py` |
| Counts quoted in the text | `results/simulation/RESULTS.md`, `results/lab/summary.md` | `analysis/report.py`, `analysis/collect.py`, `lab/run.py` |

## Drawing the figures

```bash
python -m pip install pandas numpy matplotlib
python letter/figures.py letter/results letter/figures
```

## Machines

The lab and every wall-clock measurement ran on one laptop (Intel i5-13420H,
24 GB of memory, no GPU, Ubuntu 24.04 under WSL 2). The simulations ran on
hosted machines with 8 to 44 virtual processors. A simulated result is a
function of its seed, so it does not depend on the machine;
[`docs/reproduce.md`](../docs/reproduce.md) gives the command for every result.
