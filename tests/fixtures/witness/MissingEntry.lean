import Init
import Range
import Witness

-- Negative fixture (#15): missing entry (length 2 for count 3) must fail.
example : LeanMem.check LeanMem.exampleAt 0 3 = true :=
  LeanMem.verifyInterval_sound 0 3 [(2, 2), (3, 3)] (by decide +kernel)
