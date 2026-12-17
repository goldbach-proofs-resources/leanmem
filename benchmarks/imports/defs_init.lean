import Init

namespace ImportBaseline

def checkLocal (p : Nat → Bool) (start : Nat) : Nat → Bool
  | 0 => true
  | n + 1 => checkLocal p start n && p (start + n)

def primeTrialLocal (n : Nat) : Bool :=
  n ≥ 2 && (List.range (n - 2)).all fun i => n % (i + 2) != 0

def exampleAtLocal (i : Nat) : Bool :=
  let n := 2 * i + 4
  (List.range n).any fun p => primeTrialLocal p && primeTrialLocal (n - p)

end ImportBaseline
