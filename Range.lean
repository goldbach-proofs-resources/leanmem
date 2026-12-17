import Init

namespace LeanMem

def check (p : Nat → Bool) (start : Nat) : Nat → Bool
  | 0 => true
  | n + 1 => check p start n && p (start + n)

theorem check_add (p : Nat → Bool) (s a b : Nat) :
    check p s (a + b) = (check p s a && check p (s + a) b) := by
  induction b with
  | zero => simp [check]
  | succ b ih =>
    rw [Nat.add_succ, check, ih, check, Nat.add_assoc, Bool.and_assoc]

theorem join (p : Nat → Bool) (s a b : Nat)
    (left : check p s a = true) (right : check p (s + a) b = true) :
    check p s (a + b) = true := by
  rw [check_add, left, right]
  <;> rfl

-- A synthetic workload. This tests a bounded Boolean predicate only.
def primeTrial (n : Nat) : Bool :=
  n ≥ 2 && (List.range (n - 2)).all fun i => n % (i + 2) != 0

def exampleAt (i : Nat) : Bool :=
  let n := 2 * i + 4
  (List.range n).any fun p => primeTrial p && primeTrial (n - p)

end LeanMem
