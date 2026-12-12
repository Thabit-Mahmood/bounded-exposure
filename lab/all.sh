#!/bin/sh
# Run every lab experiment in order, unattended, on labs that are already deployed.
#
#   sudo PY=$HOME/be-venv/bin/python LIVE=$HOME/lab-abilene LIVE_NAME=abilene \
#        TWIN=$HOME/lab-abilene-twin TWIN_NAME=twin RING=$HOME/lab-ring RING_NAME=ring \
#        STAGES="47.3 12.9" OUT=results/lab sh lab/all.sh
#
# Settings come from the environment:
#   PY          the Python interpreter of the environment the package is installed in
#   LIVE, TWIN  folders of the live lab and of its twin; LIVE_NAME, TWIN_NAME their lab names
#   RING        folder of a lab with a cycle of four routers (a two-by-two grid); RING_NAME its name
#   STAGES      timeouts of the Batfish stage and of the twin stage, from "lab/run.py timings"
#   OUT         folder for result files, logs and event logs (default results/lab)
#   GRAPHS      "<GraphML file>:<seeds>" pairs for the cross-check against Batfish (default none)
#   TRIAL       1 runs every step at a small size, as a rehearsal (default 0)
#
# Each step writes <OUT>/<step>.csv and <OUT>/logs/<step>.log, and one line in
# <OUT>/status.txt when it starts and when it ends. A step that fails does not
# stop the steps after it. Started again with the same settings, the script
# skips the runs that are finished: every command keeps its own checkpoint.
set -u

: "${PY:?set PY to the Python interpreter}"
: "${LIVE:?set LIVE to the folder of the live lab}"
: "${TWIN:?set TWIN to the folder of the twin lab}"
: "${STAGES:?set STAGES to the two stage timeouts}"
LIVE_NAME=${LIVE_NAME:-live}
TWIN_NAME=${TWIN_NAME:-twin}
RING=${RING:-}
RING_NAME=${RING_NAME:-ring}
OUT=${OUT:-results/lab}
GRAPHS=${GRAPHS:-}
TRIAL=${TRIAL:-0}
HERE=$(dirname "$0")

if [ "$TRIAL" = 1 ]; then
    SPEED=1 CRASH=3 INCIDENT=2 FAULT=2 UNDEFENDED=8 ATTACK=8 HORIZON=90 TAKEOVER=2 RING_SEEDS=2
    STATES=1 SCENARIOS=2
else
    SPEED=10 CRASH=90 INCIDENT=40 FAULT=20 UNDEFENDED=24 ATTACK=80 HORIZON=300 TAKEOVER=30 RING_SEEDS=30
    STATES=5 SCENARIOS=20
fi

mkdir -p "$OUT/logs"
LAB="--lab $LIVE --name $LIVE_NAME"
BOTH="$LAB --twin $TWIN --twin-name $TWIN_NAME --stage-timeouts $STAGES"

step() {
    name=$1
    shift
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) start $name" >> "$OUT/status.txt"
    "$@" > "$OUT/logs/$name.log" 2>&1
    code=$?
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) end $name exit $code" >> "$OUT/status.txt"
    echo "$name: exit $code"
    return 0
}

run() {
    "$PY" "$HERE/run.py" "$@"
}

clean() {
    run reset $LAB --twin "$TWIN" --twin-name "$TWIN_NAME" >> "$OUT/logs/reset.log" 2>&1
}

if ! run conformance $LAB > "$OUT/logs/conformance.log" 2>&1 \
        || ! run conformance --lab "$TWIN" --name "$TWIN_NAME" >> "$OUT/logs/conformance.log" 2>&1; then
    echo "conformance failed: the labs do not keep the revert-timer contract; see $OUT/logs/conformance.log"
    exit 1
fi
echo "conformance: exit 0"
clean
step agreement run agreement $LAB
clean
step speed run speed $BOTH --budget 0.1 --runs $SPEED --events "$OUT/events" --out "$OUT/lab_speed.csv"
clean
step crash run crash $LAB --runs $CRASH --out "$OUT/lab_crash.csv"
clean
step takeover run takeover $LAB --confirm-timeout 60 --runs $TAKEOVER --out "$OUT/lab_takeover.csv"
clean
step incident run incident $BOTH --budget 0.25 --horizon 150 --runs $INCIDENT --events "$OUT/events" \
    --out "$OUT/lab_incident.csv"
clean
step fault run fault $BOTH --budget 0.1 --horizon 150 --settle 8 --confirm-timeout 30 --runs $FAULT \
    --events "$OUT/events" --out "$OUT/lab_fault.csv"
clean
step attack run attack $BOTH --budget 0.1 --horizon $HORIZON --undefended-runs $UNDEFENDED --runs $ATTACK \
    --events "$OUT/events" --out "$OUT/lab_attack.csv"
clean

if [ -n "$RING" ]; then
    step interaction_routers run interaction --lab "$RING" --name "$RING_NAME" --out "$OUT/lab_interaction.csv"
fi
step interaction_batfish "$PY" "$HERE/../experiments/interaction.py" --host localhost --seeds $RING_SEEDS \
    --out "$OUT/interaction.csv"
for pair in $GRAPHS; do
    graph=${pair%%:*}
    seeds=${pair##*:}
    [ "$TRIAL" = 1 ] && seeds=1
    title=$(basename "$graph" .graphml)
    step "batfish_$title" "$PY" "$HERE/../experiments/batfish_agreement.py" --graphml "$graph" \
        --failure-depth 2 --seeds "$seeds" --states $STATES --scenarios $SCENARIOS \
        --out "$OUT/batfish_$title.csv"
done

echo "all steps done; exit codes:"
grep " end " "$OUT/status.txt" | tail -n 20
