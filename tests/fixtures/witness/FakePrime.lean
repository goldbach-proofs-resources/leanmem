import Init
import Range
import Witness

-- Negative fixture (#15): fake prime 1 must fail kernel check.
example : LeanMem.check LeanMem.exampleAt 0 1 = true :=
  LeanMem.verifyInterval_sound 0 1 [(1, 3)] (by decide +kernel)
