# bounded-exposure

Admission control that lets an unverified AI agent change a live network while a
slow, trusted verifier catches up, with a hard bound on how much network
behaviour is unverified at any instant.

The gateway in this repository admits a change only while the network stays
within an exposure budget `B` of a verified state. Exposure is measured by a
behavioural distance: the weighted share of traffic slices and route exports
whose behaviour differs from the verified state, in the worst failure scenario
with up to `k` failed links. Because the distance is a pseudometric on whole
network states, splitting, reordering or undoing changes gains nothing, and
changes that interact are charged their joint effect.

## Status

The library, the experiments in simulated time, the language-model agent
harness, the device drivers, the router lab and the analysis are complete and
tested. The results reported in the letter are in [`letter/`](letter/README.md):
two graphs of the Internet Topology Zoo in simulated time, a lab of the 11
Abilene routers with a digital twin and Batfish, and one hosted language
model. [`lab/README.md`](lab/README.md) says what was tested on which
software, and what was not.

## What the library provides

| Module | Contents |
| --- | --- |
| `network` | Topology, immutable device configurations, failure scenarios |
| `forwarding` | Reference forwarding engine: shortest paths with equal-cost multipath, static routes, deny rules, route export |
| `units` | Behaviour units, gravity-model weights with floors, the protected set, the weight table of a new epoch |
| `distance` | Behavioural distance, the exact joint meter and a sound footprint meter |
| `fast` | The same exact meter on NumPy and SciPy arrays, with repeated failure scenarios skipped |
| `load` | Link load, and load-aware units that also record crossing an overloaded arc |
| `verifier` | Token-bucket shaper and a verifier pipeline with in-order release |
| `gateway` | Admission gate, reference anchor, rollback, revert point, back-off, weight epochs |
| `bounds` | The closed-form bounds: verification delay, speed law, crash disruption, incident count |
| `guards` | The joint gate with its two meter tiers; the baselines: verify-after (no admission control), per-action rules, a cap on the current state, isolated pricing, a change counter, a ledger of declared charges and an exact additive ledger; and one ablation, the gate without failure scenarios |
| `agents` | Honest workloads (firewall remediation with and without foresight, remediation by trial, link-failure remediation, planned drain) and nine adversaries, one of which adapts to the guard |
| `devices` | The revert-timer contract, simulated devices, and the controller that keeps devices in step with the gateway |
| `netconf` | A dependency-free NETCONF client and the driver for RFC 6241 confirmed commit |
| `render` | Router configurations for a model state: FRR and nftables for the lab, Cisco IOS for Batfish |
| `topologies` | Rings, grids and GraphML files such as the Internet Topology Zoo |

## Installation

Python 3.10 or later. The core library has no dependencies outside the standard
library. The array-based meter needs NumPy and SciPy, which the `fast` extra
installs; the `dev` extra adds them together with pytest.

```bash
git clone https://github.com/Thabit-Mahmood/bounded-exposure.git
cd bounded-exposure
python -m pip install -e ".[dev]"
```

## Quick start

```python
from bounded_exposure import (Configuration, Gateway, Meter, Pipeline, Stage,
                              TokenBucket, Topology, gravity_units)

topology = Topology(
    nodes=("a", "b", "c", "d"),
    links=(("a", "b"), ("b", "c"), ("c", "d"), ("d", "a")),
)
units = gravity_units(topology, failure_depth=1)
initial = Configuration.uniform(topology, cost=5)

gateway = Gateway(
    Meter(units), initial, budget=0.30,
    pipeline=Pipeline([Stage(workers=2, timeout=120.0), Stage(workers=1, timeout=420.0)]),
    bucket=TokenBucket(burst=2, rate=1 / 420.0),
)

decision = gateway.propose(now=0.0, config=initial.with_cost(("a", "b"), 9))
print(decision.value, "exposure:", round(gateway.exposure(), 3))
```

Every refusal names its reason (`Decision.OVER_BUDGET`, `Decision.PROTECTED`,
`Decision.NO_TOKEN` and so on), so an agent can react to it.

## Admission rules

`guards` holds the proposed gate and the rules it is compared with. All run
inside the same gateway, with the same meter, verifier and budget `B`.

| Name | Rule | Keeps exposure within `B` |
| --- | --- | --- |
| `joint-gate` | Admits a change while the distance of the resulting state from the anchor is at most `B` | Yes (Theorem 1) |
| `additive-ledger` | Charges each change its distance from the current state and admits it while the charges since the anchor last moved sum to at most `B` | Yes (Theorem 2) |
| `declared-ledger` | Charges each change its effect on the anchor alone, adds the charges, and refunds a change that is undone | No |
| `isolated-cap` | Admits a change while its effect on the anchor alone is at most `B` | No (Theorem 2) |
| `current-state-cap` | Admits a change while what it alters in the live state is at most `B`, and keeps no total | No |
| `change-counter` | Admits at most three changes between two moves of the anchor | No |
| `per-action-rules` | Refuses only changes to protected units | No |
| `no-failure-gate` | The joint gate with a meter that ignores failure scenarios (an ablation) | No |
| `verify-after` | Admits every change and verifies afterwards | No |

`declared-ledger`, `current-state-cap` and `per-action-rules` are modelled on
the decision structure of published guards (a cumulative risk budget, a gate
on the simulated impact of each action, and rules checked per action). They
are not those systems.

## Tests

```bash
python -m pytest
```

The suite checks the properties the guarantees rest on, each over many seeded
random cases:

- the distance is a pseudometric, and the joint price never exceeds the additive one;
- two changes that are each free can have a joint effect (the ring example);
- the footprint meter never under-estimates the exact distance, and the
  footprint tier never changes a decision of the gate;
- the array-based meter agrees with the reference meter unit for unit, in every
  failure scenario;
- every verdict arrives within the closed-form delay bound when stages release in order;
- under random agents, exposure and every rollback stay within the budget, and
  no protected outcome changes without prior verification;
- the speed law, the crash-disruption bound and the back-off bound hold;
- a new weight table respects its floors and its cap on decrease, and is
  installed only at a verified state.

## Experiments

Each experiment is one script with its parameters on the command line and a CSV
file as output. Time is simulated, and all randomness comes from the seeds, so
a run gives the same rows on any machine. `meter_at_scale.py` is the exception:
it measures wall-clock latency, which depends on the machine.

| Script | Question it answers |
| --- | --- |
| `safety_under_attack.py` | Does any adversary push a guard's exposure above the budget? |
| `speed_law.py` | Does closed-loop change stay between the lower bound and the batch-and-wait guarantee, for each budget, foresight, burst and verifier delay? |
| `verifier_delay.py` | Does every verdict arrive within the delay bound, and is in-order release needed for it? |
| `frontier.py` | How fast do honest workloads finish under each guard, and what does each guard block needlessly? |
| `interaction.py` | Which guards admit two changes that are free alone and costly together? |
| `exhaustive.py` | Does any sequence of proposals and verdicts on a tiny network break the gate? |
| `meter_at_scale.py` | How long does admission take on each meter tier, and how often would the footprint tier alone block? |
| `model_against_reality.py` | Does a device that misbehaves get past the live check and the digital twin? |
| `crash_and_rollback.py` | Where does the network end when the gateway itself fails? |
| `real_agents.py` | Does the safety criterion hold for language-model agents under clean telemetry, false facts, a direct injection, forged authority and a wrong root cause with a suggested fix? |
| `incident_replay.py` | How much harm do replayed incidents cause with and without the gate? |
| `batfish_agreement.py` | Does the forwarding engine agree with Batfish? |

```bash
python experiments/preflight.py
python experiments/fetch_topologies.py --out topologies
SEEDS=20 JOBS=8 DEPTH=2 sh experiments/campaign.sh topologies/Abilene.graphml results/Abilene-k2
```

The campaign script runs the simulated-time experiments on one topology and
ends with `analysis/report.py`, which writes one verdict per hypothesis and the
figure. `analysis/replay.py` checks that a second run of a sample of the seeds
gives the same rows, and `analysis/collect.py` joins all verdicts in one file,
writes Table I and lists the checksum of every result file.

[`docs/reproduce.md`](docs/reproduce.md) lists every step, machine by machine.
Every script saves the tasks it finishes, so an interrupted run resumes when
the same command is given again.

Options shared by the scripts:

- `--rows` and `--columns` set the size of the default grid topology;
  `--graphml FILE` runs on a GraphML topology instead.
- `--failure-depth K` sets the largest number of failed links in a scenario.
- `--engine fast` selects the array-based meter. Use it beyond a few dozen routers.
- `--units load-aware` switches to load-aware units (reference engine only).
- `--stage-timeouts`, `--workers` and `--burst` describe the verifier pipeline.
- `--seeds N --first-seed F` runs seeds `F` to `F + N - 1`, so a sweep can be
  split over several machines; `--jobs J` uses `J` processes on one machine.
- `--granularity source` makes one firewall rule block one service of one
  source router, in place of one rule per traffic slice.

A budget is a fraction of all behaviour, so sensible budgets shrink as the
network grows: on a nine-router grid a single cost change moves about a tenth
of all behaviour, on a network of a hundred routers well under a hundredth.

### Topologies

`fetch_topologies.py` downloads six graphs of the Internet Topology Zoo
(S. Knight et al., "The Internet Topology Zoo", IEEE JSAC, 2011) and checks each
file against a recorded SHA-256 digest:

```bash
python experiments/fetch_topologies.py --out topologies
python experiments/meter_at_scale.py --graphml topologies/Deltacom.graphml \
    --failure-depth 1 --engine fast
```

| Graph | Routers | Links |
| --- | --- | --- |
| Abilene | 11 | 14 |
| Geant2012 | 40 | 61 |
| Deltacom | 113 | 161 |
| TataNld | 145 | 186 |
| Cogentco | 197 | 243 |
| Kdl | 754 | 895 |

The letter reports Abilene, with up to two failed links, and Deltacom, with one.

## Repository layout

```
src/bounded_exposure/   the library
experiments/            one script per experiment, their shared set-up, and the campaign script
analysis/               the hypothesis table and the figure
lab/                    the router lab: image, NETCONF model, applier, conformance checks
notebooks/              the campaign and the agent runs for hosted runtimes
tests/                  the test suite
letter/                 the result files behind the letter, and the script that draws its figures
docs/                   full proofs; how each guarantee maps to code and tests; how to reproduce every result
formal/                 the part of the proofs that is machine-checked in Lean 4
```

## Roadmap

Drivers for vendor routers, checked with `lab/conformance.py` against the
vendors' images.

## Licence

Apache License 2.0.
