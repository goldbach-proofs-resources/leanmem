import CompactWitness

namespace LeanMem

-- The same concrete result follows from either checker.
example : check exampleAt 0 3 = true :=
  verifyCompactInterval_sound 2 0 3 [(2, 2), (3, 3), (3, 5)] (by decide +kernel)
example : check exampleAt 0 3 = true :=
  verifyInterval_sound 0 3 [(2, 2), (3, 3), (3, 5)] (by decide +kernel)
example : check exampleAt 7 2 = true :=
  verifyCompactInterval_sound 4 7 2 [(5, 13), (3, 17)] (by decide +kernel)
example : check exampleAt 42 0 = true :=
  verifyCompactInterval_sound 0 42 0 [] (by decide +kernel)

-- An untrusted bound must not omit the square-root divisor. If the
-- bound is larger than necessary, never test a number against itself.
example : compactTrial 6 49 = false := by decide +kernel
example : compactTrial 7 49 = false := by decide +kernel
example : compactTrial 5 47 = false := by decide +kernel
example : compactTrial 6 47 = true := by decide +kernel
example : compactTrial 99 2 = true := by decide +kernel
example : compactTrial 99 3 = true := by decide +kernel
example : compactTrial 1 0 = false := by decide +kernel
example : compactTrial 1 1 = false := by decide +kernel

-- Composite, wrong sum, missing, extra and reordered entries.
example : verifyCompactInterval 3 4 1 [(3, 9)] = false := by decide +kernel
example : verifyCompactInterval 3 1 1 [(3, 5)] = false := by decide +kernel
example : verifyCompactInterval 3 0 2 [(2, 2)] = false := by decide +kernel
example : verifyCompactInterval 3 0 1 [(2, 2), (3, 3)] = false := by decide +kernel
example : verifyCompactInterval 3 0 2 [(3, 3), (2, 2)] = false := by decide +kernel

end LeanMem
