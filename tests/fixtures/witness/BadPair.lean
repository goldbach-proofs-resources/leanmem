import Init
import Range
import Witness

-- Negative fixture (#15): wrong sum (2 + 3 = 5 != 4) must fail kernel check.
example : LeanMem.check LeanMem.exampleAt 0 1 = true :=
  LeanMem.verifyInterval_sound 0 1 [(2, 3)] (by decide +kernel)
