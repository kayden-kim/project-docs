---- MODULE PointCredit ----
\* Two workers each add one point for their own request to one stored balance.
\* A confirmed point stays in the balance exactly once, also across one crash and restart.
EXTENDS Naturals, FiniteSets

CONSTANT Requests
VARIABLES balance, applied,  \* stored: the balance and the requests it already contains
          phase, seen,       \* worker memory, lost in a crash
          acked,             \* requests confirmed to their clients
          atCrash            \* <<>> until the crash, then <<applied, acked>> of that moment
vars == <<balance, applied, phase, seen, acked, atCrash>>

Init ==
    /\ balance = 0
    /\ applied = {}
    /\ phase = [r \in Requests |-> "idle"]
    /\ seen = [r \in Requests |-> 0]
    /\ acked = {}
    /\ atCrash = <<>>

\* A repeated request that is already stored is only confirmed again.
Read(r) ==
    /\ phase[r] = "idle"
    /\ r \notin acked
    /\ IF r \in applied
       THEN phase' = [phase EXCEPT ![r] = "stored"] /\ UNCHANGED seen
       ELSE phase' = [phase EXCEPT ![r] = "read"] /\ seen' = [seen EXCEPT ![r] = balance]
    /\ UNCHANGED <<balance, applied, acked, atCrash>>

\* Compare-and-set: one atomic write of both stored values, or read again.
Write(r) ==
    /\ phase[r] = "read"
    /\ IF balance = seen[r]
       THEN /\ balance' = seen[r] + 1
            /\ applied' = applied \cup {r}
            /\ phase' = [phase EXCEPT ![r] = "stored"]
       ELSE /\ phase' = [phase EXCEPT ![r] = "idle"]
            /\ UNCHANGED <<balance, applied>>
    /\ UNCHANGED <<seen, acked, atCrash>>

Ack(r) ==
    /\ phase[r] = "stored"
    /\ acked' = acked \cup {r}
    /\ phase' = [phase EXCEPT ![r] = "idle"]
    /\ UNCHANGED <<balance, applied, seen, atCrash>>

Crash ==
    /\ atCrash = <<>>
    /\ atCrash' = <<applied, acked>>
    /\ phase' = [r \in Requests |-> "idle"]
    /\ seen' = [r \in Requests |-> 0]
    /\ UNCHANGED <<balance, applied, acked>>

\* Intended end state, so that TLC reports only real deadlocks.
Finished ==
    /\ acked = Requests
    /\ UNCHANGED vars

Next == (\E r \in Requests : Read(r) \/ Write(r) \/ Ack(r)) \/ Crash \/ Finished

Spec == Init /\ [][Next]_vars

\* Retry and recovery are these worker steps. Weak fairness: none that stays enabled waits forever.
\* The crash is possible, never forced.
Fairness == \A r \in Requests : WF_vars(Read(r)) /\ WF_vars(Write(r)) /\ WF_vars(Ack(r))
FairSpec == Spec /\ Fairness

\* Safety: nothing wrong is ever stored or confirmed.
NoLostUpdate == balance >= Cardinality(applied)
NoDoubleApply == balance <= Cardinality(applied)
AckedSurvives == acked \subseteq applied

\* Progress: every request is eventually confirmed, also after the crash.
EveryRequestAcked == \A r \in Requests : <>(r \in acked)
====
