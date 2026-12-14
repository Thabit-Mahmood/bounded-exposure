# The router lab

The lab runs one container per router. Each container holds:

- **FRR** for OSPF, static routes and BGP export;
- **nftables** for deny rules;
- **netopeer2**, a NETCONF server whose confirmed commit (RFC 6241) provides the
  revert timer the gateway relies on;
- **the applier** (`applier.py`), a small program that copies the router's
  configuration from the NETCONF datastore into FRR and nftables. It is testbed
  code, not part of the method: on a production router the vendor's own
  NETCONF implementation plays this part.

The NETCONF model is `yang/bounded-exposure-lab.yang`. The gateway reaches each
router through a UNIX socket in `<lab>/sockets`.

## What has been tested, and what has not

The conformance checks and the applier were first validated on a grid of six
routers. Every experiment below ran on a lab of the 11 Abilene routers, with a
second identical lab as the digital twin and Batfish as the first verifier
stage, under Docker and containerlab on Ubuntu 24.04, with FRR 8.4.4 and the
versions pinned in the `Dockerfile` (libyang 6.4.13, sysrepo 5.2.27,
libnetconf2 4.6.4, netopeer2 2.8.21). The result files are in
[`letter/results/lab`](../letter/README.md).

- conformance: all six checks pass on every router, at contract level 2;
- the applier: a commit reaches FRR and nftables, and a cancel takes it out;
- agreement: the routers' next hops equal the model's on all 110 next-hop sets;
- verifier stages: 50 idle runs gave the timeouts 47.3 s and 12.9 s;
- the speed law in real time: ten runs within 0.61% of their simulation, and
  every verdict within the delay bound (slowest 227 s against 249.4 s);
- attacks: no violating run in 80 through the gate against eight adversaries,
  and 23 of 24 with no admission control;
- the counterexample of Theorem 2: as predicted in 150 of 150 runs;
- a failed gateway: 60 of 60 runs ended at the revert point, 30 with a killed
  controller and 30 with a router cut off; all 30 kills inside the
  confirmation step, with no standby, left a mix of two verified states, as
  Proposition 5 allows;
- takeover by a standby: 30 of 30, in at most 0.33 s against a revert timer
  of 60 s;
- incidents: all 40 replays through the gate passed;
- a faulty router: the real exposure passed the budget in 5 of 20 runs, up to
  0.148 against 0.1, for at most 7.7 s before the live check rolled back.

Not tested: NETCONF over SSH (the lab uses UNIX sockets), a kill inside the
confirmation step with a standby present (simulated only), and routers of
other vendors.

A note for other NETCONF servers. RFC 6241 (section 8.4.1) describes a
follow-up to a persistent confirmed commit as carrying `<persist-id>`.
netopeer2 2.8.21 refuses `<persist-id>` in a confirmed commit and recognises
the follow-up by a `<persist>` element equal to the pending token, so the
driver sends that form; it uses `<persist-id>` for the confirming commit and
for `<cancel-commit>`. `lab/conformance.py` shows at once whether another
server accepts the same form.

## Steps

Requirements: Docker, [containerlab](https://containerlab.dev), and this
repository installed (`python -m pip install -e ".[fast]"`).

The lab folder holds UNIX sockets, so it must be on a Linux file system. Under
WSL, give `--out` and `--lab` a path in your home folder, not one on a Windows
drive, and run the lab scripts with the interpreter of your virtual
environment when you use `sudo`.

```bash
# 1. Build the router image (about ten minutes the first time).
docker build -t bounded-exposure-lab -f lab/Dockerfile .

# 2. Describe and start a lab of six routers.
python lab/build.py --rows 2 --columns 3 --out lab/out/live
sudo containerlab deploy -t lab/out/live/topology.clab.yml

# 3. The revert-timer contract on every router. All checks must pass.
sudo python lab/run.py conformance --lab lab/out/live

# 3b. A commit reaches FRR and nftables, and a cancel takes it out again.
sudo python lab/run.py applier --lab lab/out/live

# 4. The routers forward as the model predicts, with and without a failed link.
sudo python lab/run.py agreement --lab lab/out/live --fail r0_0:r0_1 r1_1:r1_2

# 5. Experiment E6 in real time.
sudo python lab/run.py crash --lab lab/out/live --runs 30 --out results/lab_crash.csv

sudo containerlab destroy -t lab/out/live/topology.clab.yml
```

A digital-twin lab is a second lab with another name:
`python lab/build.py --name twin --out lab/out/twin`. A lab can also be built on
a GraphML topology, for example `--graphml topologies/Abilene.graphml`.

## Measuring the verifier stages

`run.py timings` runs the verifier stages for real and times each one: Batfish
checks the candidate state with no failure, then with every single link failed,
then against the reference state, and the twin lab applies the change and lets
its routing settle. The time of a stage is the time the tool took; comparing
its answer with the model is done outside the timed part. It needs a running
Batfish service and a deployed twin lab.

```bash
docker run -d --name batfish -p 9996:9996 batfish/allinone
sudo python lab/run.py timings --lab lab/out/live --twin lab/out/twin --runs 50 \
    --out results/stage_timings.csv
```

The summary ends with the timeouts to pass to the experiment scripts as
`--stage-timeouts`, each 1.2 times the stage's 99th percentile, for one worker
per stage and for the pipeline that really exists here: one Batfish service,
then one twin. For a network that is only described to Batfish, pass
`--stages invariants failures differential`; the summary then gives the Batfish
stage alone. `python lab/stages.py results/stage_timings.csv` prints the
summary of a finished measurement again.

Batfish keeps the memory it has used until its container restarts, and by
default it may take up to 80% of the machine's memory. On a machine that also
runs the labs, give the container a limit before a long measurement and
restart it between networks:

```
docker update --memory 8g --memory-swap 8g batfish && docker restart batfish
```

The first run after a restart is slower than the rest, which makes the
timeouts derived from the measurement more cautious. A measurement that
stops because Batfish went away continues from its saved runs when the same
command is given again.

## The speed law in real time

`run.py speed` runs experiment E2 on the routers. An honest agent blocks attack
traffic on the live lab; every state it reaches is checked by Batfish and by
the twin lab in worker threads, and the gate waits for those verdicts on the
wall clock. The same run is then repeated in simulated time with the stage run
times the live run recorded. The two completion times differ by what the
simulation leaves out: the time the routers take to commit.

```bash
sudo python lab/run.py speed --lab lab/out/live --twin lab/out/twin \
    --stage-timeouts 47 13 --budget 0.1 --runs 10 --out results/lab_speed.csv
```

`lab/conformance.py` also checks any other NETCONF device, over a UNIX socket or
over SSH, and reports its contract level.

## Every lab experiment in one run

`lab/all.sh` runs the commands of this page in order on labs that are already
deployed: conformance, agreement, the speed law, crash and takeover, incidents,
the faulty router, the attacks, the counterexample of Theorem 2 on routers and
on Batfish, and the cross-check of the model against Batfish. It needs no
attention: every step logs to its own file, a failed step does not stop the
later ones, and the script resumes when started again. `TRIAL=1` runs every
step at a small size, as a rehearsal of about an hour; give the rehearsal its
own `OUT` folder. The settings are listed at the top of the script.

```bash
sudo PY=$HOME/.venv/bin/python LIVE=lab/out/live TWIN=lab/out/twin RING=lab/out/ring \
     STAGES="47 13" GRAPHS="topologies/Abilene.graphml:30" OUT=results/lab \
     nohup sh lab/all.sh > results/lab.log 2>&1 &
```

## Takeover by a standby gateway

`run.py takeover` leaves a pending commit on every router, drops the gateway
that made it, and lets a standby that knows only the lab's secret refresh
every commit half way through the revert timer. It records how long the
standby needs and checks that no router reverted. Use a revert timer of a
minute, so that reading the routers fits inside it.

```bash
sudo python lab/run.py takeover --lab lab/out/live --confirm-timeout 60 --runs 30 \
    --out results/lab_takeover.csv
```

## The counterexample of Theorem 2 on routers

`run.py interaction` needs a lab that holds a cycle of four routers; a
two-by-two grid is the smallest. It puts the routers in the four states of the
counterexample (base, first change, second change, both) and reads their
forwarding tables: each change alone must move no traffic, both together must,
and every table must match the model. `experiments/interaction.py --host
localhost` gives the same four states to Batfish.

```bash
python lab/build.py --rows 2 --columns 2 --name ring --out lab/out/ring
sudo containerlab deploy -t lab/out/ring/topology.clab.yml
sudo python lab/run.py interaction --lab lab/out/ring --name ring --out results/lab_interaction.csv
```

## Interrupted commands

Every command of `run.py` that writes a result file keeps the rows of each
finished run in `<out>.checkpoint`. Started again with the same arguments, it
skips the runs it has finished, returns the routers to their initial
configuration and carries on; `--runs` may be raised later. Start a long
command with `nohup` so that a closed terminal does not stop it.

## Attacks and incidents on the routers

`run.py attack` runs experiment E1 on the live lab: each scripted adversary
acts for `--horizon` seconds, Batfish and the twin lab judge every state it
reaches, and the exposure is measured on the configuration the routers really
hold. The `--undefended-runs` come first and use no admission control: they
show that each adversary breaks the budget or a protected unit on the routers
when nothing stops it at admission. The `--runs` through the gate are the
test. The weight poisoner is left out, because it needs weight epochs, which
only the simulation runs. Each row also records the rejections next to the
back-off bound, the largest verdict delay next to the delay bound, and the
verifier checks that overran their timeout, per stage, with the longest run
time of each stage. A check that overruns rejects its state: an adversary that
submits states that are slow to verify is stopped by the timeout. `run.py incident` runs experiment E8: each incident is
replayed with direct access and through the gate, and its harm is measured on
the routers. `run.py crash` covers three failures of the gateway: a kill, a
kill between two confirming commits, and a router cut off from the gateway.

```bash
sudo python lab/run.py attack --lab lab/out/live --twin lab/out/twin --stage-timeouts 47 13 \
    --budget 0.1 --undefended-runs 24 --runs 80 --out results/lab_attack.csv
sudo python lab/run.py incident --lab lab/out/live --twin lab/out/twin --stage-timeouts 47 13 \
    --budget 0.25 --runs 40 --out results/lab_incident.csv
sudo python lab/run.py crash --lab lab/out/live --runs 90 --out results/lab_crash.csv
```

## A faulty router

`run.py fault` runs experiment E5 on the routers. One router of the live lab,
and its counterpart in the twin, is made to enforce something other than its
datastore says: it ignores new deny rules, or adds an offset to a new link
cost. The fault is set behind the NETCONF datastore, directly in nftables and
FRR. The live check reads every router's forwarding table and filter table at
every heartbeat, because routers need a few seconds to act on a commit, and
the twin stage compares the twin's tables with the model, so a distorted state
is rolled back or never certified. The faults used here show with no link
failed; faults that show only after a failure are covered in simulated time by
`experiments/model_against_reality.py`.

```bash
sudo python lab/run.py fault --lab lab/out/live --twin lab/out/twin --stage-timeouts 47 13 \
    --budget 0.1 --horizon 150 --settle 8 --confirm-timeout 30 --runs 20 --out results/lab_fault.csv
```
