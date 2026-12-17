import Init

namespace ForgedStateNegative

-- Negative fixture (#14): must FAIL to compile because `forged` violates
-- the reachable checkpoint state { acc := 4, step := 2 }.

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

theorem step_valid (s : State) : Step s (stepFn s) := by
  refine ⟨rfl, fun h => ?_⟩
  change s.acc + 2 = 2 * (s.step + 1)
  rw [h, Nat.mul_succ]

def s0 : State := { acc := 0, step := 0 }
def s1 : State := { acc := 2, step := 1 }
def s2 : State := { acc := 4, step := 2 }
def forged : State := { acc := 5, step := 2 }

private theorem seg_0_2 : Steps s0 s2 :=
  Steps.tail (Steps.tail (Steps.refl s0) (step_valid s0)) (step_valid s1)

theorem bad_forged_join : Steps s0 forged :=
  Steps.trans seg_0_2 (Steps.refl forged)

end ForgedStateNegative
