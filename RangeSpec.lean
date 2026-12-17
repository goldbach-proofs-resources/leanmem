import Init
import Range

namespace LeanMem

/-!
Pointwise specification for `LeanMem.check` on the half-open interval
`[s, s + n)`. This characterizes the finite Boolean recursion only and makes
no claim about the unbounded Goldbach conjecture.
-/

private theorem spec_and_split : ∀ {a b : Bool}, (a && b) = true → a = true ∧ b = true
  | true, true, _ => ⟨rfl, rfl⟩
  | false, _, h => Bool.noConfusion h
  | true, false, h => Bool.noConfusion h

theorem check_eq_true_iff (p : Nat → Bool) (s n : Nat) :
    check p s n = true ↔ ∀ i : Nat, i < n → p (s + i) = true := by
  induction n with
  | zero =>
    constructor
    · intro _ i hi
      exact absurd hi (Nat.not_lt_zero i)
    · intro _
      rfl
  | succ n ih =>
    constructor
    · intro h i hi
      change (check p s n && p (s + n)) = true at h
      have h1 : check p s n = true := (spec_and_split h).1
      have h2 : p (s + n) = true := (spec_and_split h).2
      cases Nat.eq_or_lt_of_le (Nat.le_of_lt_succ hi) with
      | inl heq =>
        rw [heq]
        exact h2
      | inr hlt =>
        exact ih.mp h1 i hlt
    · intro h
      change (check p s n && p (s + n)) = true
      rw [ih.mpr (fun i hi => h i (Nat.lt_succ_of_lt hi)), h n (Nat.lt_succ_self n)]
      <;> rfl

-- Length zero: vacuously true even for a constantly false predicate.
example : check (fun _ => false) 10 0 = true :=
  (check_eq_true_iff (fun _ => false) 10 0).mpr (fun _ hi => absurd hi (Nat.not_lt_zero _))

-- Non-zero start: [5, 8) = {5, 6, 7}.
example : check (fun x => decide (5 ≤ x)) 5 3 = true := by
  decide

-- Last item fails: [2, 5) = {2, 3, 4}, predicate fails at 4 = 2 + 2.
example : check (fun x => decide (x < 4)) 2 3 = false := by
  decide

-- Exclusive endpoint: [2, 5) passes even though predicate fails at 2 + 3 = 5.
example : check (fun x => decide (x < 5)) 2 3 = true ∧ decide (2 + 3 < 5) = false := by
  decide

-- Existing `join` combines adjacent ranges [5, 7) and [7, 10).
example : check (fun x => decide (5 ≤ x)) 5 5 = true :=
  join (fun x => decide (5 ≤ x)) 5 2 3 (by decide) (by decide)

#print axioms check_eq_true_iff
#print axioms join

end LeanMem
