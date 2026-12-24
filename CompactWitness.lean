import Init
import Range
import RangeSpec
import Witness

namespace LeanMem

/-!
Check the same finite witnesses as `Witness.lean`, with an untrusted shared
divisor bound `k`. Each candidate `n` must be strictly below `(k + 1)²`.
The upper limit on trial divisors is also capped at `n - 1`, so a large
bound never rejects a prime just because it divides itself.
-/

def compactTrial (k n : Nat) : Bool :=
  decide (2 ≤ n) && (decide (n < (k + 1) * (k + 1)) &&
    (List.range (min (n - 2) (k - 1))).all fun i => n % (i + 2) != 0)

-- Keep the same axiom set as verifyInterval_sound.
private theorem nonzero_test (n : Nat) : (n != 0) = true ↔ n ≠ 0 := by
  cases n with
  | zero => decide
  | succ n => exact ⟨fun _ => Nat.succ_ne_zero n, fun _ => rfl⟩

theorem compactTrial_sound (k n : Nat) (h : compactTrial k n = true) :
    primeTrial n = true := by
  have ⟨hn, hrest⟩ := Bool.and_eq_true_iff.mp h
  have ⟨hsq, htests⟩ := Bool.and_eq_true_iff.mp hrest
  have bound : n < (k + 1) * (k + 1) := of_decide_eq_true hsq
  have small (d : Nat) (hd : 2 ≤ d) (hlt : d < n) (hle : d ≤ k) : n % d ≠ 0 := by
    have hm : d - 2 ∈ List.range (min (n - 2) (k - 1)) :=
      List.mem_range.mpr (Nat.lt_min.mpr ⟨Nat.sub_lt_sub_right hd hlt,
        Nat.sub_lt_sub_right hd (Nat.lt_succ_of_le hle)⟩)
    have ht := List.all_eq_true.mp htests (d - 2) hm
    rw [Nat.sub_add_cancel hd] at ht
    exact (nonzero_test _).mp ht
  refine Bool.and_eq_true_iff.mpr ⟨hn, List.all_eq_true.mpr ?_⟩
  intro i hi
  have hi' := List.mem_range.mp hi
  let d := i + 2
  have hd : 2 ≤ d := Nat.le_add_left _ _
  have hlt : d < n := Nat.add_lt_of_lt_sub hi'
  apply (nonzero_test _).mpr
  change n % d ≠ 0
  intro hdiv
  rcases (Nat.lt_or_ge k d).symm with hle | hlarge
  · exact small d hd hlt hle hdiv
  -- A larger proper divisor has a complementary divisor between 2 and k.
  have heq := Nat.div_add_mod n d
  rw [hdiv, Nat.add_zero] at heq
  have hq : 2 ≤ n / d := by
    apply Nat.le_of_not_lt
    intro h1
    have hmul := Nat.mul_le_mul_left d (Nat.le_of_lt_succ h1)
    rw [heq, Nat.mul_one] at hmul
    exact Nat.not_le_of_gt hlt hmul
  have hqk : n / d ≤ k := by
    apply Nat.le_of_not_gt
    intro hk
    have hmul := Nat.mul_le_mul (show k + 1 ≤ d from hlarge) (show k + 1 ≤ n / d from hk)
    rw [heq] at hmul
    exact Nat.not_le_of_gt bound hmul
  exact small (n / d) hq (Nat.lt_of_le_of_lt hqk (Nat.lt_trans hlarge hlt)) hqk
    (Nat.mod_eq_zero_of_dvd ⟨d, heq.symm.trans (Nat.mul_comm _ _)⟩)

def verifyCompactPair (k i : Nat) (pq : Nat × Nat) : Bool :=
  let n := 2 * i + 4
  decide (pq.1 < n) && (decide (pq.1 + pq.2 = n) &&
    (compactTrial k pq.1 && compactTrial k pq.2))

def verifyCompactRange (k : Nat) : Nat → List (Nat × Nat) → Bool
  | _, [] => true
  | s, pq :: rest => verifyCompactPair k s pq && verifyCompactRange k (s + 1) rest

def verifyCompactInterval (k start count : Nat) (ws : List (Nat × Nat)) : Bool :=
  decide (ws.length = count) && verifyCompactRange k start ws

theorem verifyCompactRange_sound (k start : Nat) (ws : List (Nat × Nat))
    (h : verifyCompactRange k start ws = true) : verifyRange start ws = true := by
  induction ws generalizing start with
  | nil => rfl
  | cons pq rest ih =>
    have ⟨hp, hr⟩ := Bool.and_eq_true_iff.mp h
    have ⟨hlt, hp'⟩ := Bool.and_eq_true_iff.mp hp
    have ⟨hsum, hp''⟩ := Bool.and_eq_true_iff.mp hp'
    have ⟨hl, hu⟩ := Bool.and_eq_true_iff.mp hp''
    exact Bool.and_eq_true_iff.mpr ⟨Bool.and_eq_true_iff.mpr ⟨hlt,
      Bool.and_eq_true_iff.mpr ⟨hsum, Bool.and_eq_true_iff.mpr
        ⟨compactTrial_sound k _ hl, compactTrial_sound k _ hu⟩⟩⟩, ih (start + 1) hr⟩

theorem verifyCompactInterval_sound (k start count : Nat) (ws : List (Nat × Nat))
    (h : verifyCompactInterval k start count ws = true) :
    check exampleAt start count = true := by
  have ⟨hlen, hr⟩ := Bool.and_eq_true_iff.mp h
  exact verifyInterval_sound start count ws
    (Bool.and_eq_true_iff.mpr ⟨hlen, verifyCompactRange_sound k start ws hr⟩)

#print axioms compactTrial_sound
#print axioms verifyCompactInterval_sound

end LeanMem
