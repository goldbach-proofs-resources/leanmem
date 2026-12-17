import Init

namespace IntervalTemplate

/-!
Author template (#14): split an independent range proof into separate chunk
declarations and combine them via a single covering lemma. The final theorem
does not re-run tactic search on the underlying predicate.
-/

def intervalAll (P : Nat → Bool) (lo : Nat) : Nat → Bool
  | 0 => true
  | n + 1 => intervalAll P lo n && P (lo + n)

theorem intervalAll_add (P : Nat → Bool) (lo a b : Nat) :
    intervalAll P lo (a + b) = (intervalAll P lo a && intervalAll P (lo + a) b) := by
  induction b with
  | zero => simp [intervalAll]
  | succ b ih =>
    rw [Nat.add_succ, intervalAll, ih, intervalAll, Nat.add_assoc, Bool.and_assoc]

theorem intervalAll_merge (P : Nat → Bool) (lo a b : Nat)
    (hLeft : intervalAll P lo a = true)
    (hRight : intervalAll P (lo + a) b = true) :
    intervalAll P lo (a + b) = true := by
  rw [intervalAll_add, hLeft, hRight]
  <;> rfl

-- Replace with the author's own finite decidable predicate.
def samplePred (i : Nat) : Bool :=
  decide (i * i < 100)

private theorem chunk_0_4 : intervalAll samplePred 0 4 = true := by
  decide +kernel

private theorem chunk_4_4 : intervalAll samplePred 4 4 = true := by
  decide +kernel

-- Final theorem only joins already-checked adjacent subranges.
theorem combined : intervalAll samplePred 0 8 = true :=
  intervalAll_merge samplePred 0 4 4 chunk_0_4 chunk_4_4

#print axioms combined

end IntervalTemplate
