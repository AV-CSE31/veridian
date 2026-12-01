---------------------------- MODULE PermitExecution ----------------------------
EXTENDS Naturals

CONSTANT Mutation

Workers == {"worker-1", "worker-2"}
PermitStates == {"unseen", "registered", "revoked", "redeemed"}

VARIABLES permit, expired, stateCurrent, policyCurrent, revokeRequested,
          owner, intentCount, validAtRedemption, effect, receipt,
          crashed, recoveryReadFreshness

vars == <<permit, expired, stateCurrent, policyCurrent, revokeRequested,
          owner, intentCount, validAtRedemption, effect, receipt,
          crashed, recoveryReadFreshness>>

Init ==
    /\ permit = "unseen"
    /\ expired = FALSE
    /\ stateCurrent = TRUE
    /\ policyCurrent = TRUE
    /\ revokeRequested = FALSE
    /\ owner = "none"
    /\ intentCount = 0
    /\ validAtRedemption = FALSE
    /\ effect = "not-started"
    /\ receipt = FALSE
    /\ crashed = "none"
    /\ recoveryReadFreshness = FALSE

Fresh == ~expired /\ stateCurrent /\ policyCurrent

Register ==
    /\ permit = "unseen"
    /\ permit' = "registered"
    /\ UNCHANGED <<expired, stateCurrent, policyCurrent, revokeRequested, owner,
                    intentCount, validAtRedemption, effect, receipt, crashed,
                    recoveryReadFreshness>>

Revoke ==
    /\ ~revokeRequested
    /\ permit \in {"unseen", "registered"}
    /\ revokeRequested' = TRUE
    /\ permit' = IF Mutation = "forget-unseen-revoke" /\ permit = "unseen"
                 THEN permit ELSE "revoked"
    /\ UNCHANGED <<expired, stateCurrent, policyCurrent, owner, intentCount,
                    validAtRedemption, effect, receipt, crashed, recoveryReadFreshness>>

Redeem(worker) ==
    /\ permit = "registered"
    /\ worker # crashed
    /\ (Fresh \/ (Mutation = "accept-stale-time" /\ stateCurrent /\ policyCurrent))
    /\ permit' = "redeemed"
    /\ owner' = worker
    /\ intentCount' = intentCount + 1
    /\ validAtRedemption' = (Fresh /\ ~revokeRequested)
    /\ UNCHANGED <<expired, stateCurrent, policyCurrent, revokeRequested, effect,
                    receipt, crashed, recoveryReadFreshness>>

Dispatch(worker) ==
    /\ permit = "redeemed"
    /\ worker = owner
    /\ worker # crashed
    /\ effect = "not-started"
    /\ effect' = "started"
    /\ UNCHANGED <<permit, expired, stateCurrent, policyCurrent, revokeRequested,
                    owner, intentCount, validAtRedemption, receipt, crashed,
                    recoveryReadFreshness>>

CommitEffect ==
    /\ effect = "started"
    /\ effect' = "committed"
    /\ UNCHANGED <<permit, expired, stateCurrent, policyCurrent, revokeRequested,
                    owner, intentCount, validAtRedemption, receipt, crashed,
                    recoveryReadFreshness>>

Recover(worker) ==
    /\ worker # crashed
    /\ effect = "committed"
    /\ ~receipt
    /\ (Mutation # "recheck-recovery" \/ Fresh)
    /\ receipt' = TRUE
    /\ recoveryReadFreshness' = (Mutation = "recheck-recovery")
    /\ UNCHANGED <<permit, expired, stateCurrent, policyCurrent, revokeRequested,
                    owner, intentCount, validAtRedemption, effect, crashed>>

Expire ==
    /\ ~expired
    /\ expired' = TRUE
    /\ UNCHANGED <<permit, stateCurrent, policyCurrent, revokeRequested, owner,
                    intentCount, validAtRedemption, effect, receipt, crashed,
                    recoveryReadFreshness>>

RotateState ==
    /\ stateCurrent
    /\ stateCurrent' = FALSE
    /\ UNCHANGED <<permit, expired, policyCurrent, revokeRequested, owner,
                    intentCount, validAtRedemption, effect, receipt, crashed,
                    recoveryReadFreshness>>

RotatePolicy ==
    /\ policyCurrent
    /\ policyCurrent' = FALSE
    /\ UNCHANGED <<permit, expired, stateCurrent, revokeRequested, owner,
                    intentCount, validAtRedemption, effect, receipt, crashed,
                    recoveryReadFreshness>>

Crash(worker) ==
    /\ crashed = "none"
    /\ crashed' = worker
    /\ UNCHANGED <<permit, expired, stateCurrent, policyCurrent, revokeRequested,
                    owner, intentCount, validAtRedemption, effect, receipt,
                    recoveryReadFreshness>>

RecordReceipt == \E worker \in Workers : Recover(worker)

Next ==
    \/ Register
    \/ Revoke
    \/ \E worker \in Workers : Redeem(worker) \/ Dispatch(worker) \/ Crash(worker)
    \/ CommitEffect
    \/ RecordReceipt
    \/ Expire
    \/ RotateState
    \/ RotatePolicy

Spec == Init /\ [][Next]_vars /\ WF_vars(RecordReceipt)

TypeOK ==
    /\ permit \in PermitStates
    /\ owner \in Workers \cup {"none"}
    /\ crashed \in Workers \cup {"none"}
    /\ effect \in {"not-started", "started", "committed"}
    /\ intentCount \in Nat
    /\ expired \in BOOLEAN
    /\ stateCurrent \in BOOLEAN
    /\ policyCurrent \in BOOLEAN
    /\ revokeRequested \in BOOLEAN
    /\ validAtRedemption \in BOOLEAN
    /\ receipt \in BOOLEAN
    /\ recoveryReadFreshness \in BOOLEAN

DispatchHasValidIntent == effect # "not-started" => validAtRedemption /\ intentCount = 1
OneIntentPerPermit == intentCount <= 1
FreshAndUnrevokedAtRedemption == permit = "redeemed" => validAtRedemption
CommittedEffectGetsReceipt == (effect = "committed") ~> receipt
RecoveryNeverReadsFreshness == ~recoveryReadFreshness
=============================================================================
