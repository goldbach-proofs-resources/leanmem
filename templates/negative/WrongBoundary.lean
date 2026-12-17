import Init

namespace WrongBoundaryNegative

-- Negative fixture (#14): must FAIL to compile because [0, 4) and [5, 8)
-- leave a gap at index 4 instead of meeting at 0 + 4 = 4.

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

def pred (i : Nat) : Bool := decide (i != 4)

private theorem left_ok : intervalAll pred 0 4 = true := by decide
private theorem right_gap : intervalAll pred 5 3 = true := by decide

theorem bad_combined : intervalAll pred 0 8 = true :=
  intervalAll_merge pred 0 4 4 left_ok right_gap

end WrongBoundaryNegative
