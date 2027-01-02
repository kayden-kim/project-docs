---- MODULE Charge ----
\* One worker charges a job, and runs it again when its confirmation is lost.
EXTENDS Naturals

VARIABLES job, charges
vars == <<job, charges>>

Init == job = "queued" /\ charges = 0

Start == job = "queued" /\ job' = "running" /\ UNCHANGED charges

\* Two charges are enough to violate AtMostOnce, and keep the model finite.
Charge ==
    /\ job = "running"
    /\ job' = "charged"
    /\ charges' = IF charges < 2 THEN charges + 1 ELSE charges

Confirm == job = "charged" /\ job' = "done" /\ UNCHANGED charges

LoseConfirmation == job = "charged" /\ job' = "queued" /\ UNCHANGED charges

\* Intended end state, so that TLC reports only real deadlocks.
Finished == job = "done" /\ UNCHANGED vars

Next == Start \/ Charge \/ Confirm \/ LoseConfirmation \/ Finished

Spec == Init /\ [][Next]_vars /\ WF_vars(Next)

\* Safety: retried work is charged again.
AtMostOnce == charges <= 1

\* Progress: confirmations may be lost forever.
Completes == <>(job = "done")
====
