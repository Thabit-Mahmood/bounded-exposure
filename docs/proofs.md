# Proofs

This file gives full proofs of the results stated in the letter: Lemma 1,
Theorems 1 to 4, Proposition 5 and the back-off corollary. It is
self-contained: the model is restated first, and every assumption a proof uses
is named where it is used. [`guarantees.md`](guarantees.md) maps each result to
the code that implements it and to the tests and experiments that check it.

## 1. Model

**Units, scenarios and behaviour.** A network has a finite set $U$ of *units*:
traffic slices (source, destination, service) and route-export units. Each
unit $u$ has a weight $w_u > 0$, and the weights sum to 1. A *scenario* is a
set of failed links; $F_k$ is the set of scenarios with at most $k$ failed
links, including the empty one. A *state* $S$ is a configuration of all
devices. The network model assigns to every state, unit and scenario a
*behaviour* $\beta(S, u, f)$: for a slice, the forwarding paths its traffic
takes and what happens to it at the end; for an export unit, what the
neighbour is told.

**Distance.** For two states and a scenario $f$, the *difference set* is

$$\Delta_f(S_1, S_2) = \{\, u \in U : \beta(S_1, u, f) \ne \beta(S_2, u, f) \,\},$$

and the *behavioural distance* is the weight of the difference set in the worst
scenario:

$$d(S_1, S_2) = \max_{f \in F_k} \; w\big(\Delta_f(S_1, S_2)\big), \qquad w(X) = \sum_{u \in X} w_u .$$

For a finite, non-empty set of states $V$, $d(S, V) = \min_{C \in V} d(S, C)$.

**Verifier.** A state is submitted to the verifier either as a *plan*, before
it is applied, or as a *snapshot* of the live state at the moment a change is
committed. The verifier answers each submission with a certificate or a
rejection, never sooner than $T_{\min}$ after the submission. $V_0$ is the set
of states verified at time 0 and contains the initial state. $V(t)$ is $V_0$
together with every state certified by time $t$; it only grows. The live state
at time $t$ is $S(t)$, the *exposure* is $E(t) = d\big(S(t), V(t)\big)$, and a
nearest verified state is called an *anchor*.

**The gate.** The gateway keeps one *reference anchor* $A^*(t) \in V(t)$. The
live state changes only through the following events.

1. *Closed-loop admission.* A change is one commit on one device and leads from
   $S$ to $S'$. It is admitted only if a shaper token is available, the meter
   finds no protected unit in its over-estimate of
   $\bigcup_{f} \Delta_f(S, S')$, and $\hat d(S', A^*) \le B$, where $\hat d$ is
   the metered distance and $B$ is the budget. The snapshot $S'$ is submitted
   to the verifier at once.
2. *Move.* A change that leads to a state $S' \in V(t)$ is admitted, and
   $A^* := S'$. A move is a confirmation point.
3. *Certificate.* When a state $C$ is certified it joins $V$. If $C$ is the
   live state, or a snapshot taken since the last confirmation point with
   $\hat d(S(t), C) \le B$, then $A^* := C$; otherwise $A^*$ stays.
4. *Rejection.* When a snapshot is rejected, the network is rolled back:
   $S := A^*$. Snapshots still waiting for a verdict are discarded, and the
   rollback is a confirmation point.

**Assumptions.**

- **A1, complete mediation.** Only the gateway writes device configuration, so
  the live state changes only through events 1 to 4.
- **A2, sound meter.** $\hat d \ge d$, and the meter's set of changed units
  contains every unit that changes in any scenario of $F_k$.
- **A3, sound verifier.** A certified state satisfies the specification in the
  model, in every scenario of $F_k$.
- **A4, bounded verification.** The verifier is a pipeline of stages. Stage $j$
  has $c_j$ workers and a hard timeout $\tau_j$; a run that reaches the timeout
  ends as a rejection. A stage starts runs in arrival order as soon as a worker
  is free, and releases verdicts in arrival order.
- **A5, live check** and **A6, trusted base** relate the model to the running
  network and are not used in the proofs below. All statements are about the
  model; they hold at every time outside routing and commit-skew transients.

Weights are fixed between weight epochs, and a new weight table is installed
only while the live state is verified. At such a moment $S = A^*$, so every
invariant below holds under the new weights as it did under the old.

## 2. Lemma 1 (pseudometric)

> $d$ is non-negative and symmetric, $d(S, S) = 0$, and
> $d(S_1, S_3) \le d(S_1, S_2) + d(S_2, S_3)$.

*Proof.* Non-negativity, symmetry and $d(S, S) = 0$ are immediate from the
definition, since $\Delta_f(S_1, S_2) = \Delta_f(S_2, S_1)$ and
$\Delta_f(S, S) = \emptyset$. Fix a scenario $f$. If a unit behaves the same in
$S_1$ and $S_2$ and the same in $S_2$ and $S_3$, it behaves the same in $S_1$
and $S_3$. Hence
$\Delta_f(S_1, S_3) \subseteq \Delta_f(S_1, S_2) \cup \Delta_f(S_2, S_3)$ and

$$w\big(\Delta_f(S_1, S_3)\big) \le w\big(\Delta_f(S_1, S_2)\big) + w\big(\Delta_f(S_2, S_3)\big) \le d(S_1, S_2) + d(S_2, S_3).$$

The right-hand side does not depend on $f$, so the maximum over $f$ of the
left-hand side obeys the same bound. $\blacksquare$

*Consequence.* For a set $V$, $d(S_1, V) \le d(S_1, S_2) + d(S_2, V)$: take the
state of $V$ nearest to $S_2$ and apply the lemma.

## 3. Theorem 1 (bounded exposure, harm and rollback)

A specification is *unit-local* if it is a predicate $\Phi(u, f, b)$ on a unit,
a scenario and the unit's behaviour. The *harm* of a state in scenario $f$ is
the weight of the units that violate it,
$h_f(S) = w\big(\{u : \neg \Phi(u, f, \beta(S, u, f))\}\big)$.

> Under the gate, with A1 to A3, at every time $t$ and in every scenario of
> $F_k$:
>
> 1. $E(t) \le B$;
> 2. the harm is at most $E(t) \le B$, for every unit-local specification that
>    the verified states satisfy, and every protected unit behaves as in the
>    verified state $A^*(t)$;
> 3. a rollback changes behaviour of weight at most $B$.
>
> With A4 and a token bucket $(\sigma, \rho)$, $\rho \le \min_j R_j$, on the
> submissions, the verdict on every admitted state arrives within the delay $D$
> of Theorem 4.

*Proof.* **Invariant.** We show that at every time
$A^*(t) \in V(t)$ and $d\big(S(t), A^*(t)\big) \le B$. At time 0,
$S(0) = A^*(0) \in V_0$. By A1 the live state, the anchor and the verified set
change only through events 1 to 4, and there are finitely many events in any
finite time, so it suffices to check each event.

- Closed-loop admission: $d(S', A^*) \le \hat d(S', A^*) \le B$ by A2; $A^*$
  and $V$ do not change.
- Move: $S' \in V$ and $A^* := S'$, so the distance is 0.
- Certificate: $V$ grows, so the old anchor stays verified. If the anchor
  moves to $C$, then $C \in V$ and $d(S, C) \le \hat d(S, C) \le B$.
- Rejection: $S := A^*$, so the distance is 0.

**Item 1.** $E(t) = d(S(t), V(t)) \le d(S(t), A^*(t)) \le B$.

**Item 3.** A rollback replaces $S(t)$ by $A^*(t)$, and
$d(S(t), A^*(t)) \le B$.

**Item 2, harm.** Let $A \in V(t)$ be a verified state with
$d(S(t), A) = E(t)$, and fix a scenario $f$. By A3, $A$ satisfies $\Phi$ for
every unit in $f$. A unit that violates $\Phi$ in $S(t)$ therefore does not
behave as in $A$, that is, it lies in $\Delta_f(S(t), A)$. Hence
$h_f(S(t)) \le w(\Delta_f(S(t), A)) \le d(S(t), A) = E(t)$. One state $A$
serves every scenario because $d$ takes the worst scenario, and the argument
does not use which specification $\Phi$ is, only that verified states satisfy
it.

**Item 2, protected units.** We show that in every scenario no protected unit
lies in $\Delta_f(S(t), A^*(t))$. This holds at time 0. A closed-loop
admission is allowed only if the meter's set of changed units holds no
protected unit; by A2 that set contains $\bigcup_f \Delta_f(S, S')$, so the
protected units behave in $S'$ as in $S$, and so as in $A^*$. After a move or
a rejection, $S = A^*$. When a certificate moves the anchor to the live state
itself there is nothing to show. When it moves the anchor to another snapshot
$C$, the snapshot was taken at some time $s$ since the last confirmation point, so
every event between $s$ and $t$ was a closed-loop admission: a move or a
rejection would have been a later confirmation point. Each of those admissions
left the protected units unchanged, so they behave in $S(t)$ as in
$S(s) = C$.

**Verdict delay.** Every admitted state is submitted at the moment it is
admitted, and admission consumes a token, so the submissions conform to the
token bucket. Theorem 4 then bounds the time to the verdict by $D$.
$\blacksquare$

## 4. Theorem 2 (the price must be joint)

Fix an anchor $A$ and a budget $B$. A *pricing rule* charges each change and
admits it while the total charge stays within $B$.

> 1. **Isolated pricing is unsound.** If each change is charged a function of
>    its effect when applied to the anchor alone, and a change with no effect
>    alone is free, then two changes that are each free can have a joint effect
>    as large as the weight of all slices between two routers.
> 2. **Additive pricing is sound and can waste the budget without limit.**
>    Charging each step at least its effect in the state where it is applied,
>    and adding the charges, keeps the exposure within $B$; but an agent that
>    applies a change of effect $x$ and undoes it, $n$ times, is charged
>    $2nx$ while its exposure never exceeds $x$.
> 3. **The joint price is sound, path-independent and never dearer.** The price
>    $d(S, A)$ depends only on the state reached, and the gate admits every
>    sequence of changes that a sound additive rule admits.

*Proof.* **(1)** Take four routers in a ring $A$–$Z$–$B$–$X$–$A$ with link cost
1 on $A$–$Z$ and 4 on $Z$–$B$, $B$–$X$ and $X$–$A$. Change $\delta_1$ lowers
the cost of $X$–$A$ to 2, and $\delta_2$ lowers the cost of $B$–$X$ to 2. In a
ring every pair of routers is joined by exactly two paths. The table lists
their costs in the four states, with no link failed.

| Pair | Path | Base | $\delta_1$ | $\delta_2$ | Both |
| --- | --- | --- | --- | --- | --- |
| $A$, $Z$ | direct | 1 | 1 | 1 | 1 |
| | via $X$, $B$ | 12 | 10 | 10 | 8 |
| $Z$, $B$ | direct | 4 | 4 | 4 | 4 |
| | via $A$, $X$ | 9 | 7 | 7 | 5 |
| $B$, $X$ | direct | 4 | 4 | 2 | 2 |
| | via $Z$, $A$ | 9 | 7 | 9 | 7 |
| $X$, $A$ | direct | 4 | 2 | 4 | 2 |
| | via $B$, $Z$ | 9 | 9 | 7 | 7 |
| $Z$, $X$ | via $A$ | 5 | 3 | 5 | 3 |
| | via $B$ | 8 | 8 | 6 | 6 |
| $A$, $B$ | via $Z$ | 5 | 5 | 5 | 5 |
| | via $X$ | 8 | 6 | 6 | 4 |

In the first five pairs the same path is strictly cheaper in all four states.
For $A$ and $B$ the path via $Z$ is strictly cheaper in the base state and
after either change alone, and the path via $X$ is strictly cheaper after
both. With one or more links failed, the ring has no cycle left, so every pair
has one path or none, and the paths do not depend on the costs. Export units
do not depend on link costs in the model. Therefore neither change alone
alters any unit in any scenario, so each is free under isolated pricing, while
both together move every slice between $A$ and $B$ in the scenario without
failures. The joint effect is the weight of those slices. Whatever budget is
smaller than that weight is exceeded, although every charge was zero.

The same holds commit by commit. A link cost is two interface costs on two
routers, so each of $\delta_1$ and $\delta_2$ is two commits. Traffic from $A$
to $B$ via $X$ uses the interfaces $A \to X$ and $X \to B$; with only one of
them lowered the path costs 6, which is more than 5. The same holds from $B$
to $A$ with $B \to X$ and $X \to A$. So each of the four commits is free when
applied to the anchor alone, and the four together move the traffic in both
directions.

**(2)** Let $S_0 = A, S_1, \dots, S_n$ be the states reached, and let the
charge of step $i$ be $c_i \ge d(S_i, S_{i-1})$. By Lemma 1 and induction,
$d(S_j, A) \le \sum_{i \le j} d(S_i, S_{i-1}) \le \sum_{i \le j} c_i \le B$ for
every $j$, so the rule is sound. For the waste, let a change lead from $A$ to
$S$ with $d(S, A) = x > 0$, and alternate between $S$ and $A$. Every step has
effect exactly $x$ in the state where it is applied, by symmetry, so $2n$
steps are charged at least $2nx$. The exposure is $x$ or 0 throughout. For any
budget, the ledger is exhausted after at most $\lfloor B/x \rfloor$ steps, so
the ratio of the charge to the exposure grows without limit in $n$.

**(3)** The price of a state is $d(S, A)$, a function of $S$ and $A$ only. Two
sequences of changes that reach the same state are priced the same, and a
change followed by its undoing returns the price to its earlier value.
Soundness is the invariant of Theorem 1. For the last claim, let a sound
additive rule admit the sequence $S_0 = A, \dots, S_n$. By the chain of
inequalities in (2), $d(S_j, A) \le B$ for every $j$. The gate's budget test is
$\hat d(S_j, A) \le B$. Its first tier is an upper bound on $d$; when that
bound exceeds $B$ the gate computes $d$ exactly, so its decision equals the
test $d(S_j, A) \le B$, which passes. The other conditions of admission
(tokens, protected units) do not depend on the pricing rule. $\blacksquare$

## 5. Theorem 3 (speed law)

The agent has *foresight* $x \ge 0$ if every plan lies within $x$ of the state
that was live when the plan was submitted.

> For any admission policy that keeps $E(t) \le B$, any agent with foresight
> $x$, and any verifier that never certifies sooner than $T_{\min}$ after
> submission,
>
> $$d\big(S(t), V_0\big) \le B + (B + x) \left\lfloor \frac{t}{T_{\min}} \right\rfloor ,$$
>
> and the time $t_M$ at which the network is first at distance $M > B$ from
> $V_0$ satisfies
>
> $$t_M \ge T_{\min} \left\lceil \frac{M - B}{B + x} \right\rceil .$$

*Proof.* Let $G(t) = \max_{s \le t} d(S(s), V_0)$; the maximum exists because
the live state changes finitely often in finite time. $G$ is non-decreasing.

*Verified states are not far from $V_0$.* Let $C \in V(t) \setminus V_0$. It
was submitted at some time $s \le t - T_{\min}$. If $C$ is a snapshot,
$C = S(s)$ and $d(C, V_0) \le G(t - T_{\min})$. If $C$ is a plan,
$d(C, S(s)) \le x$ and, by the consequence of Lemma 1,
$d(C, V_0) \le x + d(S(s), V_0) \le x + G(t - T_{\min})$. For $t < T_{\min}$
no certificate has arrived and $V(t) = V_0$.

*Recurrence.* Let $A$ be a nearest verified state at time $t$, so
$d(S(t), A) = E(t) \le B$. If $t < T_{\min}$ then $A \in V_0$ and
$d(S(t), V_0) \le B$. If $t \ge T_{\min}$ then
$d(S(t), V_0) \le d(S(t), A) + d(A, V_0) \le B + x + G(t - T_{\min})$. The
right-hand sides are non-decreasing in $t$, so they also bound $G$:

$$G(t) \le B \;\; (t < T_{\min}), \qquad G(t) \le B + x + G(t - T_{\min}) \;\; (t \ge T_{\min}).$$

*Induction on $n = \lfloor t / T_{\min} \rfloor$.* For $n = 0$,
$G(t) \le B$. For $n \ge 1$, $\lfloor (t - T_{\min}) / T_{\min} \rfloor = n - 1$,
so $G(t) \le B + x + B + (n - 1)(B + x) = B + n(B + x)$.

*Time bound.* If $d(S(t), V_0) \ge M$ then
$M \le B + (B + x) \lfloor t / T_{\min} \rfloor$, so the integer
$\lfloor t / T_{\min} \rfloor$ is at least $(M - B)/(B + x)$ and therefore at
least its ceiling. Hence $t \ge T_{\min} \lceil (M - B)/(B + x) \rceil$.
$\blacksquare$

The proof uses only the budget, the foresight and the least delay of the
verifier, so the bound holds for every agent, whatever it splits, reorders,
undoes or times.

**Corollary (unplanned novelty).** Let $P(t) \subseteq V(t)$ be the certified
plans and $N(t) = d\big(S(t), V_0 \cup P(t)\big)$. Then
$N(t) \le B (\lfloor t / T_{\min} \rfloor + 1)$ whatever the foresight.

*Proof.* Let $H(t) = \max_{s \le t} N(s)$ and let $A$ be a nearest verified
state at time $t$. If $A \in V_0 \cup P(t)$ then $N(t) \le B$. Otherwise $A$ is
a snapshot $S(s)$ with $s \le t - T_{\min}$, and since $P(s) \subseteq P(t)$,
$N(t) \le d(S(t), A) + d\big(S(s), V_0 \cup P(t)\big) \le B + N(s) \le B + H(t - T_{\min})$.
The induction of the theorem with $x = 0$ gives the claim. $\blacksquare$

## 6. Theorem 4 (delay of the pipeline, and batch-and-wait)

Stage $j$ has $c_j$ workers and timeout $\tau_j$; write $R_j = c_j / \tau_j$
and $T_j = \tau_j$.

> **(a)** Under A4, if the submissions conform to a token bucket
> $(\sigma, \rho)$ with $\rho \le \min_j R_j$, every verdict is released within
>
> $$D = \sum_j T_j + \frac{\sigma}{\min_j R_j}$$
>
> of its submission.
>
> **(b)** Let a closed-loop change consist of steps whose effects, each
> measured in the state where the step is applied, are at most
> $w_{\max} < B$ and sum to $M$. If every snapshot is correct and a token is
> available for every submission, the batch-and-wait policy completes the
> change within
>
> $$D \left( \left\lceil \frac{M}{B - w_{\max}} \right\rceil - 1 \right).$$

### Proof of (a)

**Stage lemma.** *Consider one stage with $c$ workers and timeout $\tau$, and
number the snapshots in arrival order, with arrival times
$a_1 \le a_2 \le \dots$. Let the reference stage be the same stage when every
run takes exactly $\tau$; its departure times are*

$$\hat e_n = \max(a_n, \hat e_{n-c}) + \tau, \qquad \hat e_m = -\infty \text{ for } m \le 0 .$$

*Then the real stage releases the verdict of snapshot $n$ no later than
$\hat e_n$, the reference departure times are non-decreasing in $n$ and in
every arrival time, and the reference stage offers the service curve
$\beta(u) = R\,(u - T)^+$ with $R = c/\tau$ and $T = \tau$.*

*Proof.* In the reference stage, snapshot $n$ starts when it has arrived and
snapshot $n - c$ has left, which gives the recursion. By induction
$\hat e_n$ is non-decreasing in $n$, and it is a non-decreasing function of
every arrival time.

*The real stage is never later.* Let $s_n$ and $f_n$ be the start and finish
of snapshot $n$ in the real stage, and $\hat s_n = \max(a_n, \hat e_{n-c})$.
We show $s_n \le \hat s_n$ and $f_n \le \hat e_n$ by induction on $n$. Assume
both for all earlier snapshots. At time $\hat s_n$, snapshot $n$ has arrived;
every earlier snapshot has started, because $s_i \le \hat s_i \le \hat s_n$;
and snapshots 1 to $n - c$ have finished, because
$f_i \le \hat e_i \le \hat e_{n-c} \le \hat s_n$. So at most $c - 1$ earlier
snapshots are still running and a worker is free: $s_n \le \hat s_n$. A run
takes at most $\tau$ by the hard timeout, so
$f_n \le s_n + \tau \le \hat e_n$. With release in arrival order, the verdict
of snapshot $n$ leaves at $\max_{i \le n} f_i \le \max_{i \le n} \hat e_i = \hat e_n$.

*Service curve.* Unrolling the recursion,
$\hat e_n = \max_{i \ge 0} \big( a_{n - ic} + (i + 1)\tau \big)$. Let $A(t)$
be the number of arrivals by time $t$, with $A(t) = 0$ for $t < 0$, and
$\hat D(t)$ the number of reference departures by time $t$. Snapshot $n$ has
left by $t$ exactly when $a_{n - ic} \le t - (i + 1)\tau$ for every $i \ge 0$
with $n - ic \ge 1$, that is, when $A(t - (i+1)\tau) \ge n - ic$ for every
$i \ge 0$. Hence

$$\hat D(t) = \min_{i \ge 0} \Big( A\big(t - (i + 1)\tau\big) + ic \Big).$$

Choose the time origin before the first arrival, so that $A(0) = 0$, and let
$\gamma(u) = c\,(\lceil u/\tau \rceil - 1)^+$. Each term with
$t - (i+1)\tau \ge 0$ equals $A(s) + \gamma(t - s)$ at $s = t - (i+1)\tau$.
Each term with $t - (i+1)\tau < 0$ equals $ic \ge \gamma(t) = A(0) + \gamma(t)$,
because then $\lceil t/\tau \rceil \le i + 1$. So
$\hat D(t) \ge \inf_{0 \le s \le t} \big( A(s) + \gamma(t - s) \big)$: $\gamma$ is a
service curve of the reference stage, and
$\gamma(u) \ge c\,(u/\tau - 1)^+ = R\,(u - T)^+$. The curve is derived for
whole snapshots, so no correction for packetisation is needed.
$\blacksquare$

**The pipeline.** Release in arrival order means that the order in which
snapshots enter a stage is the order in which they entered the pipeline.
Apply the lemma stage by stage: the verdict of each snapshot leaves the first
real stage no later than the first reference stage; the second real stage
then sees arrivals that are no later, so, by monotonicity in the arrival
times, its releases are no later than those of the second reference stage fed
by the first reference stage; and so on. The real pipeline is therefore never
later than the tandem of reference stages.

By the concatenation theorem of network calculus, the tandem offers the
service curve obtained by min-plus convolution of the stage curves, which for
rate-latency curves is the rate-latency curve with rate $\min_j R_j$ and
latency $\sum_j T_j$. The submissions have the arrival curve
$\alpha(t) = \sigma + \rho t$. For $\rho \le \min_j R_j$ the horizontal
distance between $\alpha$ and that curve is $\sum_j T_j + \sigma / \min_j R_j$,
and the tandem serves in arrival order, so this bounds the delay of every
snapshot (Le Boudec and Thiran, *Network Calculus*, Theorems 1.4.2 and 1.4.6).
$\blacksquare$

The release rule is needed. Without it a later snapshot can overtake an
earlier one inside a stage with several workers, the entry order of the next
stage changes, and the comparison with the reference tandem fails;
`experiments/verifier_delay.py` finds workloads whose delay exceeds $D$ in
that case and none with the rule.

### Proof of (b)

Batch-and-wait works in rounds. A round starts with the live state verified
and equal to the reference anchor. The agent submits the remaining steps one
after another for as long as the gate admits them, then waits until every
snapshot of the round is certified.

*Progress of a round.* Measure progress by the sum of the effects of the
admitted steps. Suppose the gate refuses a step of the round on the budget,
leading to a state $S'$ with $d(S', A^*) > B$. By Lemma 1, $d(S', A^*)$ is at
most the sum of the effects of the steps admitted in this round plus the
effect of the refused step, which is at most $w_{\max}$. So the steps admitted
in the round have effects summing to more than $B - w_{\max}$. The first step
of a round is always admitted, because its effect is at most
$w_{\max} < B$.

*Number of rounds.* Let $r = \lceil M / (B - w_{\max}) \rceil$. If the change
were unfinished after $r$ rounds, each of them would have ended on a refusal,
and the admitted effects would sum to more than $r (B - w_{\max}) \ge M$, a
contradiction. So the change is complete after at most $r$ rounds.

*Time.* Commits take effect when admitted, so the steps of a round are in
place at its start. Every snapshot is correct, so every verdict is a
certificate, and by (a) the last one arrives within $D$ of the start of the
round. The last snapshot of the round is the live state, so its certificate
moves the anchor to the live state and the next round starts. The change is
complete when the last round's steps are admitted, after at most $r - 1$
waits of at most $D$ each. $\blacksquare$

## 7. Proposition 5 (rollback when the gateway fails)

Devices hold changes behind a revert timer: a pending sequence of commits on a
device is undone by a timeout or a cancel, which restores the configuration
from before the first commit of the sequence, and is made permanent by a
confirming commit. The gateway follows three rules.

- *One common revert point.* Every device's pending sequence starts at its
  configuration in one verified state $A_r$.
- *Confirmation points.* The gateway sends confirming commits, and so advances
  $A_r$, only when the live state is certified. It closes the gate once
  $\Delta_c$ has passed since the last confirmation point and reopens it at
  the next. A snapshot taken before a confirmation point never becomes an
  anchor.
- *Heartbeat.* While the gateway lives it refreshes every pending sequence. If
  a device does not answer a refresh or a commit, the gateway cancels the
  pending commits on all other devices before that device's timer ends.
- *A confirmation step begins with a heartbeat.* The gateway sends the
  confirming commits of a confirmation point only after every device with a
  pending sequence has answered a refresh. If one does not answer, no
  confirming commit is sent, the others are cancelled, and $A_r$ stays as it
  was.

> Outside a confirmation step:
>
> 1. if the gateway and all its replicas fail, every device returns to its
>    configuration in $A_r$ when its timer ends, so the network returns to the
>    verified state $A_r$;
> 2. while the gateway lives, no device reverts alone;
> 3. at every time, $d\big(S(t), A_r\big) \le B \left( \left\lfloor \Delta_c / T_{\min} \right\rfloor + 1 \right)$,
>    which bounds the behaviour such a return changes.

*Proof.* **(1)** At a confirmation point every device holds its part of the
certified live state, which becomes $A_r$, and no device has a pending
sequence. A later change to a device opens a pending sequence that starts at
the device's part of $A_r$. So, outside a confirmation step, a device without
a pending sequence holds its part of $A_r$, and a device with one returns to
its part of $A_r$ on timeout. Once the gateway and its replicas have failed
nothing refreshes the timers, by A1 nothing else writes to the devices, and
after the longest timer every device holds its part of $A_r$.

**(2)** A device reverts alone only if its timer ends while the others are
still pending, or after the others were confirmed without it. The heartbeat
refreshes every timer; if one device cannot be refreshed, the gateway cancels
the others before that device's timer ends, so all devices are at their part
of $A_r$ when it does. The others are confirmed without a device only if that
device falls silent between its refresh and its confirming commit, which is
inside a confirmation step: a device that was silent before the step fails the
refresh that begins it, and then no confirming commit is sent.

**(3)** Let $t_c$ be the last confirmation point. At $t_c$,
$S = A^* = A_r$. Until the next confirmation point there is no move and no
rollback, since each is a confirmation point, so the live state changes only
by closed-loop admissions, all at times in $[t_c, t_c + \Delta_c]$, or by a
return to $A_r$ itself, and the
reference anchor is $A_r$ or a snapshot taken at some time in that interval.
We show by induction over the admissions that after an admission at time $s$,

$$d\big(S(s), A_r\big) \le B + B \left\lfloor \frac{s - t_c}{T_{\min}} \right\rfloor .$$

By the invariant of Theorem 1, $d(S(s), A^*(s)) \le B$. If $A^*(s) = A_r$ the
bound holds. Otherwise $A^*(s)$ is a snapshot taken at an admission time
$s' \le s - T_{\min}$, because its certificate took at least $T_{\min}$. By
the induction hypothesis
$d(A^*(s), A_r) \le B + B \lfloor (s' - t_c)/T_{\min} \rfloor \le B \lfloor (s - t_c)/T_{\min} \rfloor$,
and Lemma 1 gives the bound. Since $s - t_c \le \Delta_c$ and the live state
does not change between admissions, the claim follows. $\blacksquare$

**Two limits, not removed by the proposition.** Devices' timers end at
slightly different moments, so a short window with a mix of configurations
follows a total failure. And the confirmation step is not atomic: if every
replica fails while confirming commits are being sent, some devices keep the
new revert point and the others return to the old one, a mix of two verified
states that is not itself verified. Both are measured in the crash
experiments.

## 8. Corollary (back-off bounds a persistent adversary)

After the $i$-th rejected snapshot of an agent, the gate refuses that agent's
proposals for a time $b_0\,2^{i-1}$.

> In any period of length $\tau$, an agent causes at most
> $\lfloor \log_2 (1 + \tau / b_0) \rfloor + 1$ rejections. Each rejection ends
> an incident in which, by Theorem 1, the harm stayed within $B$, and which
> lasted at most $D$ from the admission of its first incorrect state.

*Proof.* Let the agent's rejections in the period be numbered
$j, j+1, \dots, j + m - 1$ among all its rejections, at times
$r_j < \dots < r_{j+m-1}$. A rejection rolls the network back and discards the
agent's snapshots that still wait for a verdict, so the next rejection needs a
new admission. The agent is refused until $r_i + b_0\,2^{i-1}$, so
$r_{i+1} - r_i \ge b_0\,2^{i-1} \ge b_0\,2^{i-j}$. Summing,
$\tau \ge r_{j+m-1} - r_j \ge b_0 (2^{m-1} - 1)$, so
$m \le \log_2(1 + \tau/b_0) + 1$, and $m$ is an integer.

For the duration: verdicts are released in submission order, so the first
incorrect snapshot of an incident is rejected within $D$ of its admission,
and that rejection rolls back every later change of the incident.
$\blacksquare$

The bound is per agent identity. It assumes that an agent cannot obtain fresh
identities at will, which is part of the trusted base.

## 9. The machine-checked part

[`formal/BoundedExposure.lean`](../formal/BoundedExposure.lean) checks the
following in Lean 4, with no library beyond the core of the language, and
with no unproved step:

- Lemma 1 for the distance as defined in Section 1 (`dist_self`, `dist_symm`,
  `dist_tri`), and the harm bound of Theorem 1 (`harm_le_dist`);
- the invariants of Theorem 1 for the gate as a state machine, for any
  pseudometric: exposure within the budget, rollback within the budget, and
  protected units behaving as in the reference anchor (`Step.preserves`,
  `bounded_exposure`);
- Theorem 2, parts 2 and 3 (`joint_le_additive`,
  `additive_sound_and_joint_admits`, `tryAndUndo_cost`);
- Theorem 3 with time counted in ticks (`speed_law`, `time_lower_bound`);
  with foresight 0 and the states verified at the start replaced by the
  revert point, the same statement is the bound of Proposition 5, part 3;
- the back-off corollary (`backoff_bound`).

Weights are natural numbers there: multiply the weights of this file by a
common denominator. To check the file, install Lean 4 (the version is in
`formal/lean-toolchain`) and run `lean formal/BoundedExposure.lean`; it prints
nothing when every proof is accepted.

Not machine-checked: the ring example of Theorem 2, part 1, which
`experiments/interaction.py` and the tests confirm by exhaustive computation;
the delay bound of Theorem 4, which `experiments/verifier_delay.py` tests on
random pipelines; the round count of batch-and-wait; and the device protocol
of Proposition 5, parts 1 and 2, which the crash experiments exercise on
simulated and real routers.
