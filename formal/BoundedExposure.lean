/-!
# Machine-checked core of the bounded-exposure results

This file checks, in Lean 4 without any library beyond the core, the parts of
the proofs in `docs/proofs.md` that are pure reasoning about the behavioural
distance and about the gate as a state machine:

* Lemma 1 for the concrete distance (worst scenario of the weight of the units
  that behave differently), and the harm bound of Theorem 1;
* the invariants of Theorem 1 for the gate (exposure, rollback and protected
  units), for any pseudometric;
* Theorem 2, parts 2 and 3 (the additive rule is sound, a change that is tried
  and undone is charged again each time, and the joint price never exceeds the
  additive one);
* Theorem 3 (the speed law) in discrete time, and its form used for
  Proposition 5, part 3;
* the back-off corollary.

Weights are natural numbers: multiply the weights of the letter by a common
denominator. The ring example of Theorem 2, the delay bound of Theorem 4 and
the device protocol of Proposition 5 are not in this file; they are checked by
computation in the tests and experiments.
-/

namespace BoundedExposure

/-! ## The concrete distance: Lemma 1 and the harm bound -/

section Concrete

variable {U Scen Beh State : Type} [DecidableEq Beh]

/-- The weight of the units of `units` that satisfy `p`. -/
def weightOf (w : U → Nat) (p : U → Bool) (units : List U) : Nat :=
  ((units.filter p).map w).sum

theorem weightOf_nil (w : U → Nat) (p : U → Bool) : weightOf w p [] = 0 := rfl

theorem weightOf_cons (w : U → Nat) (p : U → Bool) (u : U) (rest : List U) :
    weightOf w p (u :: rest) = (if p u then w u else 0) + weightOf w p rest := by
  unfold weightOf
  by_cases h : p u <;> simp [List.filter, h]

/-- If every unit counted by `p` is counted by `q` or by `r`, its weight is at most the sum. -/
theorem weightOf_le_add (w : U → Nat) (p q r : U → Bool)
    (h : ∀ u, p u = true → q u = true ∨ r u = true) (units : List U) :
    weightOf w p units ≤ weightOf w q units + weightOf w r units := by
  induction units with
  | nil => simp [weightOf_nil]
  | cons u rest ih =>
    rw [weightOf_cons, weightOf_cons, weightOf_cons]
    have hu := h u
    cases hpu : p u <;> cases hqu : q u <;> cases hru : r u <;>
      simp [hpu, hqu, hru] at hu ⊢ <;> omega

theorem weightOf_le_of_imp (w : U → Nat) (p q : U → Bool)
    (h : ∀ u, p u = true → q u = true) (units : List U) :
    weightOf w p units ≤ weightOf w q units := by
  induction units with
  | nil => simp [weightOf_nil]
  | cons u rest ih =>
    rw [weightOf_cons, weightOf_cons]
    have hu := h u
    cases hpu : p u <;> cases hqu : q u <;> simp [hpu, hqu] at hu ⊢ <;> omega

theorem weightOf_false (w : U → Nat) (units : List U) : weightOf w (fun _ => false) units = 0 := by
  induction units with
  | nil => rfl
  | cons u rest ih => rw [weightOf_cons]; simp [ih]

/-- The largest value of `g` over a list of scenarios (0 for the empty list). -/
def maxOver (g : Scen → Nat) : List Scen → Nat
  | [] => 0
  | f :: rest => max (g f) (maxOver g rest)

theorem le_maxOver (g : Scen → Nat) {f : Scen} {scens : List Scen} (h : f ∈ scens) :
    g f ≤ maxOver g scens := by
  induction scens with
  | nil => cases h
  | cons f' rest ih =>
    simp only [maxOver]
    rcases List.mem_cons.mp h with rfl | hin
    · exact Nat.le_max_left _ _
    · exact Nat.le_trans (ih hin) (Nat.le_max_right _ _)

theorem maxOver_le (g : Scen → Nat) (scens : List Scen) (K : Nat)
    (h : ∀ f, f ∈ scens → g f ≤ K) : maxOver g scens ≤ K := by
  induction scens with
  | nil => simp [maxOver]
  | cons f rest ih =>
    simp only [maxOver]
    exact Nat.max_le.mpr ⟨h f (List.mem_cons_self), ih (fun f' hf' => h f' (List.mem_cons_of_mem _ hf'))⟩

variable (units : List U) (scens : List Scen) (w : U → Nat) (beh : State → Scen → U → Beh)

/-- The weight of the units that behave differently in `a` and `b` in scenario `f`. -/
def diffWeight (f : Scen) (a b : State) : Nat :=
  weightOf w (fun u => decide (beh a f u ≠ beh b f u)) units

/-- The behavioural distance: the weight of the difference in the worst scenario. -/
def dist (a b : State) : Nat :=
  maxOver (fun f => diffWeight units w beh f a b) scens

theorem diffWeight_self (f : Scen) (a : State) : diffWeight units w beh f a a = 0 := by
  unfold diffWeight
  have : (fun u => decide (beh a f u ≠ beh a f u)) = (fun _ => false) := by
    funext u; simp
  rw [this]
  exact weightOf_false w units

theorem diffWeight_symm (f : Scen) (a b : State) :
    diffWeight units w beh f a b = diffWeight units w beh f b a := by
  unfold diffWeight
  have : (fun u => decide (beh a f u ≠ beh b f u)) = (fun u => decide (beh b f u ≠ beh a f u)) := by
    funext u
    by_cases h : beh a f u = beh b f u
    · simp [h]
    · have h' : ¬ beh b f u = beh a f u := fun e => h e.symm
      simp [h, h']
  rw [this]

theorem diffWeight_tri (f : Scen) (a b c : State) :
    diffWeight units w beh f a c ≤ diffWeight units w beh f a b + diffWeight units w beh f b c := by
  unfold diffWeight
  apply weightOf_le_add
  intro u hu
  have hac : beh a f u ≠ beh c f u := by simpa using hu
  by_cases hab : beh a f u = beh b f u
  · right
    have : beh b f u ≠ beh c f u := fun e => hac (hab.trans e)
    simpa using this
  · left
    simpa using hab

/-- Lemma 1: the distance of a state to itself is zero. -/
theorem dist_self (a : State) : dist units scens w beh a a = 0 := by
  unfold dist
  have := maxOver_le (fun f => diffWeight units w beh f a a) scens 0
    (fun f _ => by simp [diffWeight_self])
  omega

/-- Lemma 1: the distance is symmetric. -/
theorem dist_symm (a b : State) : dist units scens w beh a b = dist units scens w beh b a := by
  unfold dist
  have : (fun f => diffWeight units w beh f a b) = (fun f => diffWeight units w beh f b a) := by
    funext f; exact diffWeight_symm units w beh f a b
  rw [this]

/-- Lemma 1: the triangle inequality. -/
theorem dist_tri (a b c : State) :
    dist units scens w beh a c ≤ dist units scens w beh a b + dist units scens w beh b c := by
  unfold dist
  apply maxOver_le
  intro f hf
  have h1 := diffWeight_tri units w beh f a b c
  have h2 := le_maxOver (fun f => diffWeight units w beh f a b) hf
  have h3 := le_maxOver (fun f => diffWeight units w beh f b c) hf
  omega

/-- The harm of a state in a scenario: the weight of the units that violate the specification. -/
def harm (spec : Scen → U → Beh → Bool) (f : Scen) (a : State) : Nat :=
  weightOf w (fun u => !spec f u (beh a f u)) units

/-- Theorem 1, harm: if the state `v` satisfies the specification in scenario `f`, the harm of
any state `a` in `f` is at most its distance to `v`. -/
theorem harm_le_dist (spec : Scen → U → Beh → Bool) (f : Scen) (hf : f ∈ scens) (a v : State)
    (hv : ∀ u, spec f u (beh v f u) = true) :
    harm units w beh spec f a ≤ dist units scens w beh a v := by
  have h1 : harm units w beh spec f a ≤ diffWeight units w beh f a v := by
    unfold harm diffWeight
    apply weightOf_le_of_imp
    intro u hu
    have hbad : spec f u (beh a f u) = false := by simpa using hu
    have : beh a f u ≠ beh v f u := by
      intro e
      rw [e, hv u] at hbad
      cases hbad
    simpa using this
  have h2 := le_maxOver (fun f => diffWeight units w beh f a v) hf
  unfold dist
  omega

end Concrete

/-! ## Results that hold for any pseudometric -/

/-- A behavioural pseudometric with natural-number values. -/
structure Pseudometric (State : Type) where
  d : State → State → Nat
  self : ∀ s, d s s = 0
  symm : ∀ a b, d a b = d b a
  tri : ∀ a b c, d a c ≤ d a b + d b c

variable {State : Type}

/-! ### Theorem 2, parts 2 and 3 -/

/-- The sum of the effects of the steps of a path that starts at `s`. -/
def pathCost (m : Pseudometric State) : State → List State → Nat
  | _, [] => 0
  | s, t :: rest => m.d s t + pathCost m t rest

/-- The state a path that starts at `s` ends in. -/
def endOf : State → List State → State
  | s, [] => s
  | _, t :: rest => endOf t rest

/-- The joint price of the state reached never exceeds the sum of the step charges. -/
theorem joint_le_additive (m : Pseudometric State) (s : State) (path : List State) :
    m.d s (endOf s path) ≤ pathCost m s path := by
  induction path generalizing s with
  | nil => simp [endOf, pathCost, m.self]
  | cons t rest ih =>
    have h1 := m.tri s t (endOf t rest)
    have h2 := ih t
    simp only [endOf, pathCost]
    omega

theorem pathCost_append (m : Pseudometric State) (s : State) (p q : List State) :
    pathCost m s (p ++ q) = pathCost m s p + pathCost m (endOf s p) q := by
  induction p generalizing s with
  | nil => simp [pathCost, endOf]
  | cons t rest ih => simp only [List.cons_append, pathCost, endOf, ih t]; omega

/-- Theorem 2, parts 2 and 3: if an additive rule whose charges are at least the step effects
admits a path within the budget, then every state on the path is within the budget of the start.
So the additive rule is sound, and the joint gate admits every step of the path. -/
theorem additive_sound_and_joint_admits (m : Pseudometric State) (B : Nat) (s : State)
    (pre rest : List State) (h : pathCost m s (pre ++ rest) ≤ B) :
    m.d s (endOf s pre) ≤ B := by
  have h1 := joint_le_additive m s pre
  have h2 := pathCost_append m s pre rest
  omega

/-- Applying a change and undoing it, `n` times. -/
def tryAndUndo (a s : State) : Nat → List State
  | 0 => []
  | n + 1 => s :: a :: tryAndUndo a s n

/-- Theorem 2, part 2: a change of effect `x` that is tried and undone `n` times is charged
`2 n x` by an exact additive rule, and the network ends where it started. -/
theorem tryAndUndo_cost (m : Pseudometric State) (a s : State) (n : Nat) :
    pathCost m a (tryAndUndo a s n) = 2 * n * m.d a s ∧ endOf a (tryAndUndo a s n) = a := by
  induction n with
  | zero => simp [tryAndUndo, pathCost, endOf]
  | succ n ih =>
    obtain ⟨hc, he⟩ := ih
    refine ⟨?_, ?_⟩
    · simp only [tryAndUndo, pathCost, hc, m.symm s a]
      have : 2 * (n + 1) * m.d a s = 2 * n * m.d a s + 2 * m.d a s := by
        rw [Nat.mul_add 2 n 1, Nat.add_mul]
      omega
    · simp only [tryAndUndo, endOf, he]

/-! ### Theorem 1: the invariants of the gate -/

/-- What the gate keeps: the live state, the reference anchor, the verified states, and the
snapshots taken since the last confirmation point. -/
structure Config (State : Type) where
  live : State
  anchor : State
  verified : State → Prop
  recent : List State

/-- The events of the gate. `dhat` is the metered distance and `same` relates two states in
which every protected unit behaves the same in every scenario. -/
inductive Step (B : Nat) (dhat : State → State → Nat) (same : State → State → Prop) :
    Config State → Config State → Prop
  /-- A closed-loop change, admitted within the budget and with no protected unit changed. -/
  | closedLoop (c : Config State) (s : State) (hb : dhat s c.anchor ≤ B) (hp : same c.live s) :
      Step B dhat same c { c with live := s, recent := s :: c.recent }
  /-- A move to a verified state; a confirmation point. -/
  | move (c : Config State) (s : State) (hv : c.verified s) :
      Step B dhat same c { live := s, anchor := s, verified := c.verified, recent := [] }
  /-- A certificate that leaves the anchor where it is. -/
  | certify (c : Config State) (x : State) :
      Step B dhat same c { c with verified := fun s => c.verified s ∨ s = x }
  /-- A certificate for the live state or for a recent snapshot within the budget, which becomes
  the anchor. -/
  | certifyAnchor (c : Config State) (x : State) (hx : x = c.live ∨ x ∈ c.recent)
      (hb : dhat c.live x ≤ B) :
      Step B dhat same c { c with verified := fun s => c.verified s ∨ s = x, anchor := x }
  /-- A rejection: the network returns to the anchor; a confirmation point. -/
  | reject (c : Config State) :
      Step B dhat same c { c with live := c.anchor, recent := [] }

/-- The invariant of Theorem 1. -/
def Inv (m : Pseudometric State) (B : Nat) (same : State → State → Prop) (c : Config State) : Prop :=
  c.verified c.anchor ∧ m.d c.live c.anchor ≤ B ∧ same c.anchor c.live ∧
    ∀ x, x ∈ c.recent → same x c.live

/-- Every event of the gate keeps the invariant, given a sound meter (A2). -/
theorem Step.preserves (m : Pseudometric State) (B : Nat) (dhat : State → State → Nat)
    (same : State → State → Prop)
    (sound : ∀ a b, m.d a b ≤ dhat a b)
    (refl : ∀ a, same a a) (trans : ∀ a b c, same a b → same b c → same a c)
    {c c' : Config State} (hstep : Step B dhat same c c') (hinv : Inv m B same c) :
    Inv m B same c' := by
  obtain ⟨hver, hd, hsame, hrecent⟩ := hinv
  cases hstep with
  | closedLoop s hb hp =>
    refine ⟨hver, Nat.le_trans (sound s c.anchor) hb, trans _ _ _ hsame hp, ?_⟩
    intro x hx
    rcases List.mem_cons.mp hx with rfl | hin
    · exact refl _
    · exact trans _ _ _ (hrecent x hin) hp
  | move s hv =>
    refine ⟨hv, ?_, refl s, ?_⟩
    · simp [m.self]
    · intro x hx; cases hx
  | certify x =>
    exact ⟨Or.inl hver, hd, hsame, hrecent⟩
  | certifyAnchor x hx hb =>
    refine ⟨Or.inr rfl, Nat.le_trans (sound c.live x) hb, ?_, hrecent⟩
    rcases hx with rfl | hin
    · exact refl _
    · exact hrecent x hin
  | reject =>
    refine ⟨hver, ?_, refl _, ?_⟩
    · simp [m.self]
    · intro x hx; cases hx

/-- A configuration the gate can reach from `c`. -/
inductive Reachable (B : Nat) (dhat : State → State → Nat) (same : State → State → Prop)
    (c : Config State) : Config State → Prop
  | start : Reachable B dhat same c c
  | next {c1 c2 : Config State} : Reachable B dhat same c c1 → Step B dhat same c1 c2 →
      Reachable B dhat same c c2

/-- Theorem 1: from a verified initial state, at every reachable configuration the exposure is
within the budget, a rollback moves the network by at most the budget, and the protected units
behave as in the verified reference anchor. -/
theorem bounded_exposure (m : Pseudometric State) (B : Nat) (dhat : State → State → Nat)
    (same : State → State → Prop)
    (sound : ∀ a b, m.d a b ≤ dhat a b)
    (refl : ∀ a, same a a) (trans : ∀ a b c, same a b → same b c → same a c)
    (s0 : State) (verified0 : State → Prop) (h0 : verified0 s0)
    (c : Config State)
    (hreach : Reachable B dhat same
      { live := s0, anchor := s0, verified := verified0, recent := [] } c) :
    (∃ v, c.verified v ∧ m.d c.live v ≤ B) ∧ m.d c.live c.anchor ≤ B ∧ same c.anchor c.live := by
  have hinv : Inv m B same c := by
    induction hreach with
    | start =>
      refine ⟨h0, ?_, refl s0, ?_⟩
      · simp [m.self]
      · intro x hx; cases hx
    | next _ hstep ih => exact Step.preserves m B dhat same sound refl trans hstep ih
  exact ⟨⟨c.anchor, hinv.1, hinv.2.1⟩, hinv.2.1, hinv.2.2.1⟩

/-! ### Theorem 3: the speed law, in discrete time -/

/-- Theorem 3. Time is counted in ticks and `S t` is the live state at tick `t`. `dV0` is the
distance to the states verified at the start. At every tick the state is within `B` of a state
verified at the start, or within `B` of a state `a` that was submitted at least `Tmin` ticks
earlier, at a tick `s`, and that lay within `x` of the live state at `s` (a snapshot has
`a = S s`; a plan has foresight `x`). Then the distance from the start grows by at most `B + x`
per `Tmin` ticks. -/
theorem speed_law (m : Pseudometric State) (dV0 : State → Nat)
    (hV0 : ∀ a b, dV0 a ≤ m.d a b + dV0 b)
    (S : Nat → State) (B x Tmin : Nat) (hT : 0 < Tmin)
    (h : ∀ t, dV0 (S t) ≤ B ∨
      ∃ a s, s + Tmin ≤ t ∧ m.d (S t) a ≤ B ∧ m.d a (S s) ≤ x) :
    ∀ t, dV0 (S t) ≤ B + (t / Tmin) * (B + x) := by
  intro t
  induction t using Nat.strongRecOn with
  | _ t ih =>
    rcases h t with hnear | ⟨a, s, hle, hB, hx⟩
    · exact Nat.le_trans hnear (Nat.le_add_right _ _)
    · have hs : s < t := by omega
      have ihs := ih s hs
      have h1 := hV0 (S t) a
      have h2 := hV0 a (S s)
      have hk : s / Tmin + 1 ≤ t / Tmin := by
        have hdiv : (s + Tmin) / Tmin ≤ t / Tmin := Nat.div_le_div_right hle
        rw [Nat.add_div_right s hT] at hdiv
        exact hdiv
      have hmul : (s / Tmin + 1) * (B + x) ≤ (t / Tmin) * (B + x) := Nat.mul_le_mul_right _ hk
      rw [Nat.add_mul, Nat.one_mul] at hmul
      generalize (s / Tmin) * (B + x) = p at ihs hmul
      generalize (t / Tmin) * (B + x) = q at hmul ⊢
      omega

/-- The time bound of Theorem 3: a state at distance `M` from the start cannot be live before
`Tmin` times the number of whole steps of size `B + x` that `M - B` needs. -/
theorem time_lower_bound (B x Tmin M t n : Nat)
    (hreach : M ≤ B + (t / Tmin) * (B + x)) (hn : B + n * (B + x) < M) :
    (n + 1) * Tmin ≤ t := by
  have hlt : n * (B + x) < (t / Tmin) * (B + x) := by omega
  have hnk : n < t / Tmin := Nat.lt_of_mul_lt_mul_right hlt
  have h1 : (n + 1) * Tmin ≤ (t / Tmin) * Tmin := Nat.mul_le_mul_right _ hnk
  exact Nat.le_trans h1 (Nat.div_mul_le_self t Tmin)

/-! ### The back-off corollary -/

/-- If the gate refuses an agent for `b0 * 2 ^ i` after its rejection number `i` (counted from
0), so that the next rejection comes at least that much later, then `m` further rejections take
at least `b0 * (2 ^ m - 1)`. -/
theorem backoff_bound (r : Nat → Nat) (b0 : Nat) (h : ∀ i, r i + b0 * 2 ^ i ≤ r (i + 1)) :
    ∀ m, r 0 + b0 * (2 ^ m - 1) ≤ r m := by
  intro m
  induction m with
  | zero => simp
  | succ m ih =>
    have hstep := h m
    have hpos : 1 ≤ 2 ^ m := Nat.one_le_two_pow
    have hsplit : 2 ^ (m + 1) - 1 = (2 ^ m - 1) + 2 ^ m := by
      rw [Nat.pow_succ]; omega
    rw [hsplit, Nat.mul_add]
    omega

end BoundedExposure
