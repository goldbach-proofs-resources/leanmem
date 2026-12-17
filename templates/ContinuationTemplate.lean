import Init

namespace ContinuationTemplate

/-!
Author template (#14): split a sequential computation across declarations by
passing an explicit intermediate `State` together with an invariant `Inv`, then
composing segment proofs via `Steps.trans`. Introduces zero new axioms.
-/

structure State where
  acc : Nat
  step : Nat

def stepFn (s : State) : State :=
  { acc := s.acc + 2, step := s.step + 1 }

def Inv (s : State) : Prop :=
  s.acc = 2 * s.step

def Step (s1 s2 : State) : Prop :=
  s2 = stepFn s1 ∧ (Inv s1 → Inv s2)

inductive Steps : State → State → Prop where
  | refl (s : State) : Steps s s
  | tail {a b c : State} : Steps a b → Step b c → Steps a c

theorem Steps.trans {a b c : State} (hab : Steps a b) : Steps b c → Steps a c
  | Steps.refl _ => hab
  | Steps.tail hbc hstep => Steps.tail (Steps.trans hab hbc) hstep

theorem Steps.preserves_inv {a b : State} : Steps a b → Inv a → Inv b
  | Steps.refl _, ha => ha
  | Steps.tail hab hstep, ha => hstep.2 (Steps.preserves_inv hab ha)

theorem step_valid (s : State) : Step s (stepFn s) := by
  refine ⟨rfl, fun h => ?_⟩
  change s.acc + 2 = 2 * (s.step + 1)
  rw [h, Nat.mul_succ]

-- Explicit intermediate checkpoints.
def s0 : State := { acc := 0, step := 0 }
def s1 : State := { acc := 2, step := 1 }
def s2 : State := { acc := 4, step := 2 }
def s3 : State := { acc := 6, step := 3 }
def s4 : State := { acc := 8, step := 4 }

private theorem seg_0_2 : Steps s0 s2 :=
  Steps.tail (Steps.tail (Steps.refl s0) (step_valid s0)) (step_valid s1)

private theorem seg_2_4 : Steps s2 s4 :=
  Steps.tail (Steps.tail (Steps.refl s2) (step_valid s2)) (step_valid s3)

-- Final theorems only compose already-proved segments.
theorem final_state : Steps s0 s4 :=
  Steps.trans seg_0_2 seg_2_4

theorem final_inv : Inv s4 :=
  Steps.preserves_inv final_state rfl

#print axioms final_state
#print axioms final_inv

end ContinuationTemplate
