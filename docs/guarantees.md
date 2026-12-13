# Guarantees and where they live in the code

Each result of the letter maps to one piece of the library and to the tests that
check it over seeded random cases. The full proofs are in
[`proofs.md`](proofs.md), and the part of them that is machine-checked is in
[`formal/BoundedExposure.lean`](../formal/BoundedExposure.lean).

| Result | Statement | Code | Tests |
| --- | --- | --- | --- |
| Lemma 1 | The behavioural distance is a pseudometric | `distance.Meter.distance` | `test_distance.py::test_distance_is_a_pseudometric` |
| Theorem 1 | Exposure, and every rollback, stay within the budget; protected outcomes never change unverified | `gateway.Gateway.propose`, `Gateway._settle` | `test_gateway.py::test_safety_invariants_hold_under_random_agents` |
| Theorem 2 | Isolated pricing is unsound, additive pricing wastes budget, the joint price is never dearer | `guards.IsolatedCap`, `guards.DeclaredLedger`, `guards.AdditiveLedger`, `guards.JointGate` | `test_guards.py`, `test_distance.py::test_two_free_changes_have_a_joint_effect`, `experiments/interaction.py`, `lab/run.py interaction` |
| Theorem 3 | The network moves at most `B + (B + x) * floor(t / T_min)` from its initially verified states | `bounds.distance_bound` | `test_gateway.py::test_speed_law_without_foresight` |
| Theorem 4 | Every verdict arrives within `sum T_j + burst / min R_j` under in-order release | `verifier.Pipeline`, `bounds.delay_bound` | `test_verifier.py::test_every_verdict_arrives_within_the_delay_bound`, `experiments/verifier_delay.py` |
| Proposition 5 | A total gateway failure lands on a verified state within a bounded distance | `gateway.Gateway.crash`, `bounds.crash_disruption_bound` | `test_gateway.py::test_crash_lands_on_a_verified_state_within_the_bound` |
| Corollary | Doubling back-off bounds the incidents of a persistent adversary | `bounds.incident_bound` | `test_gateway.py::test_doubling_backoff_bounds_a_persistent_adversary` |

## Engineering claims and their checks

| Claim | Code | Tests |
| --- | --- | --- |
| The footprint is a sound over-estimate of the changed units | `distance.footprint` | `test_distance.py::test_footprint_never_underestimates`, `test_distance.py::test_footprint_covers_every_local_change` |
| The footprint tier changes how fast the gate decides, never what it decides | `guards.JointGate` | `test_guards.py::test_the_footprint_tier_never_changes_a_decision` |
| The array-based meter equals the reference meter in every scenario | `fast.FastMeter` | `test_fast.py` |
| A new weight table keeps its floors and its cap on decrease, and enters only at a verified state | `units.reweighted`, `gateway.Gateway.start_epoch` | `test_units.py`, `test_gateway.py::test_a_weight_table_is_installed_only_at_a_verified_state` |
| Load-aware units keep the distance a pseudometric and never lower it | `load.load_aware` | `test_load.py::test_load_aware_distance_is_a_pseudometric_and_never_smaller` |
| Devices keep the revert-timer contract; a dead controller leaves the network at the revert point; one silent device makes all fall back, whether a heartbeat, a commit or the start of a confirmation step finds it | `devices.SimulatedDevice`, `devices.Controller` | `test_devices.py` |
| The live check rolls back real exposure above the budget | `devices.Controller.live_check` | `test_devices.py::test_the_live_check_rolls_back_real_exposure_above_the_budget` |
| The NETCONF driver keeps the contract on a real server | `netconf.NetconfDevice` | `lab/conformance.py`, on the routers of the lab |
| A device's configuration survives the trip through the NETCONF model | `netconf.part_to_xml`, `netconf.part_from_xml` | `test_render.py` |

## Modelling choices

- **States, not changes.** The meter compares whole network states. A change is
  admitted or refused by the state it would produce.
- **Protection is defined on outcomes.** A protected slice may be rerouted, and
  the rerouting is metered like any other change. Whether it is delivered may
  not change without prior verification.
- **One commit, one device.** A closed-loop change is a single commit on a
  single device, so every intermediate state of a larger change is metered. A
  change that spans devices is submitted as a plan and applied once certified.
- **One commit, one verdict.** Every admitted state is judged, including a
  state the agent withdraws before its verdict. A snapshot taken before a
  confirmation point is still judged but can never become the reference anchor.
- **Two device levels.** A level 2 device accepts follow-up commits on a pending
  commit; a level 1 device holds one pending commit at a time, and the gateway
  waits for a confirmation point before changing it again.
- **Cheapest check first.** The gate checks for a verification token before it
  meters a proposal, so a flood of proposals cannot make it meter more states
  than it can verify.
- **Weights are fixed within an epoch.** A new table is built from offered load
  measured at ingress, never falls below a fixed fraction of the old one, and
  is installed only at a verified state, where exposure is zero under any
  weights.
- **Repeated failure scenarios are skipped.** Failing a link that no shortest
  path and no usable static route uses leaves every next-hop table unchanged,
  so the array-based meter evaluates such a scenario once, as its smaller twin.
- **Load-aware units are optional.** By default link load is a global property
  for a verifier stage to check. With load-aware units a slice that starts or
  stops crossing an overloaded arc counts as changed.
- **Route first, then filter.** A router with no route to a destination drops
  the traffic whatever its deny rules say, and a deny rule acts only on traffic
  the router would forward. Real routers and Batfish behave this way, and the
  cross-check against Batfish exercises this order in every sampled state.
- **Foresight is a plan.** An agent that plans ahead submits the state it wants
  to reach and moves there once the state is certified. The speed law then
  allows the budget plus the size of that plan per verification delay.
