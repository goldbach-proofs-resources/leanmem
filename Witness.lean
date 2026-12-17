import Init
import Range
import RangeSpec

namespace LeanMem

/-!
Certificate verification for the synthetic `exampleAt` predicate (#15).
An untrusted external generator emits candidate pairs `(p, q)` for each even
number `n = 2 * i + 4`. Lean independently verifies:
  1. candidate range (`p < n`),
  2. exact sum (`p + q = n`),
  3. `primeTrial p = true` and `primeTrial q = true`,
  4. exact ordered interval coverage (length equals `count`).

Semantic note: `primeTrial` is the bounded Boolean trial-division predicate
from `Range.lean`, NOT Mathlib's `Nat.Prime`. `verifyInterval_sound` establishes
`check exampleAt start count = true` only; it does not prove the unbounded
Goldbach conjecture.
-/

def verifyPair (i : Nat) (pq : Nat × Nat) : Bool :=
  let n := 2 * i + 4
  let p := pq.1
  let q := pq.2
  decide (p < n) && (decide (p + q = n) && (primeTrial p && primeTrial q))

def verifyRange : Nat → List (Nat × Nat) → Bool
  | _, [] => true
  | s, pq :: rest => verifyPair s pq && verifyRange (s + 1) rest

def verifyInterval (start count : Nat) (ws : List (Nat × Nat)) : Bool :=
  decide (ws.length = count) && verifyRange start ws

private theorem witness_and_split : ∀ {a b : Bool}, (a && b) = true → a = true ∧ b = true
  | true, true, _ => ⟨rfl, rfl⟩
  | false, _, h => Bool.noConfusion h
  | true, false, h => Bool.noConfusion h

theorem verifyPair_sound (i : Nat) (pq : Nat × Nat)
    (h : verifyPair i pq = true) : exampleAt i = true := by
  cases pq with
  | mk p q =>
    change (decide (p < 2 * i + 4) &&
      (decide (p + q = 2 * i + 4) && (primeTrial p && primeTrial q))) = true at h
    have h1 : decide (p < 2 * i + 4) = true := (witness_and_split h).1
    have hr1 := (witness_and_split h).2
    have h2 : decide (p + q = 2 * i + 4) = true := (witness_and_split hr1).1
    have hr2 := (witness_and_split hr1).2
    have hp_prime : primeTrial p = true := (witness_and_split hr2).1
    have hq_prime : primeTrial q = true := (witness_and_split hr2).2
    have hp_lt : p < 2 * i + 4 := of_decide_eq_true h1
    have hpq : p + q = 2 * i + 4 := of_decide_eq_true h2
    have hq_eq : (2 * i + 4) - p = q := by
      rw [← hpq]
      exact Nat.add_sub_cancel_left p q
    have hboth : (primeTrial p && primeTrial ((2 * i + 4) - p)) = true := by
      rw [hp_prime, hq_eq, hq_prime]
      <;> rfl
    change (List.range (2 * i + 4)).any
      (fun x => primeTrial x && primeTrial ((2 * i + 4) - x)) = true
    exact List.any_eq_true.mpr (Exists.intro p (And.intro (List.mem_range.mpr hp_lt) hboth))

theorem verifyRange_sound (ws : List (Nat × Nat)) (start : Nat)
    (h : verifyRange start ws = true) :
    ∀ i : Nat, i < ws.length → exampleAt (start + i) = true := by
  induction ws generalizing start with
  | nil =>
    intro i hi
    exact absurd hi (Nat.not_lt_zero i)
  | cons pq rest ih =>
    intro i hi
    change (verifyPair start pq && verifyRange (start + 1) rest) = true at h
    have hp : verifyPair start pq = true := (witness_and_split h).1
    have hr : verifyRange (start + 1) rest = true := (witness_and_split h).2
    cases i with
    | zero =>
      rw [Nat.add_zero]
      exact verifyPair_sound start pq hp
    | succ k =>
      have hk : k < rest.length := Nat.lt_of_succ_lt_succ hi
      have hstep : exampleAt ((start + 1) + k) = true := ih (start + 1) hr k hk
      have heq : (start + 1) + k = start + (k + 1) := by
        rw [Nat.add_assoc, Nat.add_comm 1 k]
      rw [heq] at hstep
      exact hstep

theorem verifyInterval_sound (start count : Nat) (ws : List (Nat × Nat))
    (h : verifyInterval start count ws = true) :
    check exampleAt start count = true := by
  change (decide (ws.length = count) && verifyRange start ws) = true at h
  have hlen : ws.length = count := of_decide_eq_true (witness_and_split h).1
  have hrange : verifyRange start ws = true := (witness_and_split h).2
  apply (check_eq_true_iff exampleAt start count).mpr
  intro i hi
  rw [← hlen] at hi
  exact verifyRange_sound ws start hrange i hi

-- Positive sanity example: i = 0, 1, 2 (n = 4, 6, 8).
example : check exampleAt 0 3 = true :=
  verifyInterval_sound 0 3 [(2, 2), (3, 3), (3, 5)] (by decide +kernel)

-- Negative checks: fake prime, wrong sum, out-of-range, missing, reordered.
example : verifyPair 0 (1, 3) = false := by decide
example : verifyPair 0 (2, 3) = false := by decide
example : verifyPair 0 (4, 0) = false := by decide
example : verifyInterval 0 3 [(2, 2), (3, 3)] = false := by decide
example : verifyInterval 0 2 [(3, 3), (2, 2)] = false := by decide

#print axioms verifyPair_sound
#print axioms verifyInterval_sound

end LeanMem
