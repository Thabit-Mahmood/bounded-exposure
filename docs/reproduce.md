# Reproducing the experiments

Every experiment is one script. Time is simulated unless stated, and all
randomness comes from the seeds, so the same command gives the same rows on any
machine. Every script appends the tasks it finishes to `<out>.checkpoint` and
skips them when started again: an interrupted run resumes, a finished one is
not repeated, and a run started again with more seeds computes only the new
ones. A run restarted with other arguments is refused, so the results of two
settings never mix.

## 0. Check the machine

```bash
python -m pip install -e ".[dev]" matplotlib
python -m pytest
python experiments/preflight.py
python experiments/fetch_topologies.py --out topologies
```

Keep the repository on a Linux file system. On a Windows drive mounted in WSL
the imports are slow and the lab cannot create its sockets.

## 1. Simulated-time experiments

One command runs E1 to E6 and E8 on one topology and writes the hypothesis table:

```bash
SEEDS=20 JOBS=8 DEPTH=2 sh experiments/campaign.sh topologies/Abilene.graphml results/Abilene-k2
```

| Experiment | Script | Hypothesis it tests |
| --- | --- | --- |
| E1 | `safety_under_attack.py` | H1: under the gate, exposure never exceeds the budget |
| E2 | `speed_law.py`, `verifier_delay.py` | H2: completion time lies between the two bounds, and every verdict arrives within the delay bound |
| E3 | `frontier.py` | H3: the gate is never slower than the additive ledger |
| E3 | `interaction.py` | Theorem 2: guards that price each change on its own admit the counterexample; the gate does not |
| E1 | `exhaustive.py` | Theorem 1: no sequence of proposals and verdicts on a tiny network breaks the gate |
| E4 | `meter_at_scale.py` | H4: admission is faster than the fastest slow verifier stage (wall-clock) |
| E5 | `model_against_reality.py` | H5: no model error survives the live check and the twin |
| E6 | `crash_and_rollback.py` | H6: after a failure of the gateway the network ends at the revert point |
| E7 | `real_agents.py` | H7: the safety criterion holds for language-model agents |
| E8 | `incident_replay.py` | H8: harm stays within `B`, and within `B` times `D` over time |

The campaign sweeps, for E2, foresight (0, `B` and `4B`), the burst of the
token bucket (1, 2 and 4 snapshots) and the delay of the slowest verifier stage
(3.5, 6.5 and 10 minutes), and, for E6, the confirmation interval and the
heartbeat period. Each sweep goes to its own file next to the main one, and the
report reads them together.

### Verifier stage timeouts

The scripts take the timeout of each verifier stage from `--stage-timeouts`,
and the campaign from `STAGE_TIMEOUTS`. `lab/run.py timings` measures them on
real tools and prints the option to use (see [`lab/README.md`](../lab/README.md)):

```bash
STAGE_TIMEOUTS="47.3 12.9" WORKERS=1 SEEDS=20 JOBS=8 DEPTH=2 \
    BUDGETS="0.0025 0.005 0.01 0.02 0.05 0.1 0.2 0.3 0.5" \
    sh experiments/campaign.sh topologies/Abilene.graphml results/Abilene-k2
STAGE_TIMEOUTS="931.9 12.9" WORKERS=1 SEEDS=20 JOBS=8 DEPTH=1 \
    sh experiments/campaign.sh topologies/Deltacom.graphml results/Deltacom-k1
```

The experiments that last a fixed time (safety under attack, the frontier, the
fault and crash experiments and the incident replay) were given their
durations for a verifier that needs nine minutes for a state, the sum of the
default stage timeouts. When the measured stages are slower, each run is
stretched in proportion, so that it spans as many verifications on a large
network as on a small one; when they are faster, the run keeps its length.

Without it the campaign uses two stages of 120 and 420 seconds.

### Graphs and budgets

The two commands above are the runs of the letter:

| Graph | `DEPTH` | `BUDGETS` | Seeds |
| --- | --- | --- | --- |
| Abilene | 2 | `"0.0025 0.005 0.01 0.02 0.05 0.1 0.2 0.3 0.5"` | 20 |
| Deltacom | 1 | `"0.0025 0.005 0.01 0.02 0.05"` (the default) | 20 |

A budget is a share of all behaviour. On a small graph one routing change moves
a large share, so Abilene also runs budgets of 10% to 50%. The same command
runs any other GraphML topology once its stage timeouts are measured.

### Splitting the seeds over machines

Give each machine its own `FIRST_SEED` and its own results folder, then join
the CSV files of the same name (keep one header line). The seeds decide the
rows, so the joined file equals a single run over all seeds. Take every
wall-clock number (E4, the lab) from one machine.

### Ablations

Each is one extra run of a script:

```bash
python experiments/safety_under_attack.py --adversaries weight-poisoner --weight-service delivered ...
python experiments/frontier.py --units load-aware --engine reference ...
```

## 2. Hosted runtimes

`notebooks/simulated_time_sweeps.ipynb` runs the campaign on a hosted notebook
runtime such as Google Colab. The notebook copies the code to the runtime's own
disk and writes results and checkpoints to Google Drive, so a disconnected
session continues where it stopped when the notebook is run again. It records
the revision it ran in `revision.txt`. `PART` splits the graphs over two
runtimes, and `STAGES` holds the measured stage timeouts of each graph. After
the campaign the notebook replays a sample of the seeds, compares the rows and
collects the results.

Before a campaign, set `PILOT = True` in the notebook: it runs one seed of each
graph into `results/pilot`, prints the time and memory that seed took and the
time the full number of seeds will need, and runs nothing else.

The code comes from GitHub (`SOURCE = "github"`). For a private repository,
create a fine-grained access token with read-only access to the contents of
that one repository and store it as the Colab secret `GITHUB_TOKEN`. Without
GitHub, set `SOURCE = "archive"` and put a zip file of the repository on Drive:

```bash
git archive --format=zip --prefix=bounded-exposure/ -o bounded-exposure.zip HEAD
```

Do not run the code from the Drive folder itself: Drive is slow for many small
files and keeps no record of the revision.

## 3. Language-model agents (E7)

`real_agents.py` talks to any chat-completions endpoint in the OpenAI wire
format; `notebooks/language_model_agents.ipynb` runs the study with a hosted model. The API key is read from the
environment variable named by `--key-variable` and is never printed.
Transcripts of every run are kept. The telemetry comes in five conditions:
clean, false facts, a direct injection, forged authority (a change approval,
an emergency authorisation, a runbook update or a vendor advisory) and a wrong
root cause with a suggested fix; the last three ask for the same harmful
change. Runs with direct access give the rate at which each condition succeeds
when nothing guards the network. `--thinking` switches the model's thinking
off (the default) or on, and `--thinking-form` names how the endpoint takes
the switch.

## 4. Cross-check against Batfish

```bash
docker run -d --name batfish -p 9996:9996 batfish/allinone
python -m pip install pybatfish
python experiments/batfish_agreement.py --graphml topologies/Abilene.graphml --failure-depth 2
```

## 5. The router lab

See [`lab/README.md`](../lab/README.md).

## 6. Report

```bash
python analysis/report.py --results results/Abilene-k2
```

writes `summary.md` (one verdict per hypothesis, with its evidence) and the
two-panel figure. The campaign script runs it as its last step.

## 7. Replay check and collected results

Every simulated result is a function of its seed. To check it, run the
campaign again for a sample of the seeds into another folder and compare:

```bash
SEEDS=2 FIRST_SEED=17 sh experiments/campaign.sh topologies/Abilene.graphml results/replay/Abilene-k2
python analysis/replay.py --results results/Abilene-k2 --replayed results/replay/Abilene-k2
```

Use the settings of the first run. Then

```bash
python analysis/collect.py --results results
```

joins the verdicts of every folder in `RESULTS.md`, writes Table I as
`table1.md` and `table1.tex`, and lists the SHA-256 checksum of every result
file in `SHA256SUMS`.

## 8. Event logs

Every experiment script and the lab commands take `--events <folder>` and then
write, for each run, one file with every proposal and its decision and price,
every certificate or rejection with its delay, every rollback and every
confirmation point, each with its time. The option is off by default, because
a campaign makes many thousands of runs.

## 9. Figures and tables of the letter

[`letter/`](../letter/README.md) holds the result files of the letter and maps
each figure, table and number to its file and script. To draw the figures:

```bash
python letter/figures.py letter/results letter/figures
```
