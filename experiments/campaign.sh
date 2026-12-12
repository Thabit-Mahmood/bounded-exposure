#!/bin/sh
# Run every simulated-time experiment on one topology, with the parameters of
# the experiment specification: the budget sweep, foresight 0, B and 4B, bursts
# of 1, 2 and 4 snapshots, digital-twin delays of 3.5, 6.5 and 10 minutes, and
# three confirmation intervals and heartbeat periods.
#
#   sh experiments/campaign.sh topologies/Geant2012.graphml results/Geant2012
#
# Settings come from the environment: SEEDS (30), FIRST_SEED (0), JOBS (1),
# DEPTH (1), ENGINE (fast), BUDGETS (0.25% to 5% of behaviour; a network of a
# few dozen routers also needs budgets of 10% to 50%, see docs/reproduce.md),
# STAGE_TIMEOUTS (the verifier stages' timeouts in seconds, "120 420" unless
# measured with lab/run.py timings) and WORKERS (workers per stage; needed when
# STAGE_TIMEOUTS does not list two stages). An interrupted run resumes when started again with
# the same settings, because every script keeps the tasks it has finished.
# ONCE=1 adds the two experiments that use their own small network: the
# counterexample of Theorem 2 and the exhaustive search (SEARCH_DEPTH, 6).
set -eu

GRAPH=$1
OUT=$2
SEEDS=${SEEDS:-30}
FIRST_SEED=${FIRST_SEED:-0}
JOBS=${JOBS:-1}
DEPTH=${DEPTH:-1}
ENGINE=${ENGINE:-fast}
BUDGETS=${BUDGETS:-"0.0025 0.005 0.01 0.02 0.05"}
STAGES=${STAGE_TIMEOUTS:-"120 420"}
HERE=$(dirname "$0")

python() {
    echo "== $(basename "$1" .py), $(date -u +%H:%M) UTC"
    command python "$@"
}

NETWORK="--graphml $GRAPH --failure-depth $DEPTH --engine $ENGINE --seeds $SEEDS --first-seed $FIRST_SEED --jobs $JOBS"
COMMON="$NETWORK --stage-timeouts $STAGES"
if [ -n "${WORKERS:-}" ]; then
    COMMON="$COMMON --workers $WORKERS"
fi
# The stages before the last one, for the sweep of the last stage's delay.
case "$STAGES" in
    *" "*) EARLIER="${STAGES% *} " ;;
    *) EARLIER="" ;;
esac
FASTEST=$(echo "$STAGES" | tr ' ' '\n' | sort -g | head -1)

python "$HERE/safety_under_attack.py" $COMMON --budgets $BUDGETS --out "$OUT/safety_under_attack.csv"
LAW="$COMMON --budgets $BUDGETS --granularity source --tick 5"
python "$HERE/speed_law.py" $LAW --foresights 0 1 4 --out "$OUT/speed_law.csv"
python "$HERE/speed_law.py" $LAW --bursts 1 2 4 --out "$OUT/speed_law_burst.csv"
for TWIN in 210 390 600; do
    python "$HERE/speed_law.py" $LAW --stage-timeouts $EARLIER$TWIN --out "$OUT/speed_law_twin_$TWIN.csv"
done
# A change of the size reported as typical for a production backbone: about 1% of behaviour.
python "$HERE/speed_law.py" $COMMON --budgets 0.0025 0.005 --granularity slice --change 0.01 --tick 5 \
    --out "$OUT/speed_law_typical.csv"
python "$HERE/verifier_delay.py" --seeds 10000 --jobs "$JOBS" --out "$OUT/verifier_delay.csv"
python "$HERE/frontier.py" $COMMON --budgets 0 $BUDGETS --granularity source --out "$OUT/frontier.csv"
python "$HERE/meter_at_scale.py" $NETWORK --budgets $BUDGETS --out "$OUT/meter_at_scale.csv"
if [ "$DEPTH" != 1 ]; then
    python "$HERE/meter_at_scale.py" --graphml "$GRAPH" --failure-depth 1 --engine "$ENGINE" --seeds "$SEEDS" \
        --first-seed "$FIRST_SEED" --jobs "$JOBS" --budgets $BUDGETS --out "$OUT/meter_at_scale_depth_1.csv"
fi
python "$HERE/crash_and_rollback.py" $COMMON --out "$OUT/crash_and_rollback.csv"
for INTERVAL in 900 3600; do
    python "$HERE/crash_and_rollback.py" $COMMON --confirmation-interval "$INTERVAL" \
        --out "$OUT/crash_and_rollback_interval_$INTERVAL.csv"
done
for HEARTBEAT in 2 10; do
    python "$HERE/crash_and_rollback.py" $COMMON --tick "$HEARTBEAT" \
        --out "$OUT/crash_and_rollback_heartbeat_$HEARTBEAT.csv"
done
python "$HERE/incident_replay.py" $COMMON --out "$OUT/incident_replay.csv"
if [ "${ONCE:-0}" = 1 ]; then
    # These two do not depend on the topology; run them in one campaign only.
    python "$HERE/interaction.py" --failure-depth 2 --engine "$ENGINE" --seeds "$SEEDS" \
        --first-seed "$FIRST_SEED" --jobs "$JOBS" --out "$OUT/interaction.csv"
    python "$HERE/exhaustive.py" --depth "${SEARCH_DEPTH:-6}" --seeds 5 --jobs "$JOBS" --out "$OUT/exhaustive.csv"
fi
python "$HERE/model_against_reality.py" $COMMON --out "$OUT/model_against_reality.csv"
python "$HERE/../analysis/report.py" --results "$OUT" --fastest-stage "$FASTEST"
