import Init
import Range
import Witness

-- Negative fixture (#15): reordered entries must fail kernel check.
example : LeanMem.check LeanMem.exampleAt 0 2 = true :=
  LeanMem.verifyInterval_sound 0 2 [(3, 3), (2, 2)] (by decide +kernel)
