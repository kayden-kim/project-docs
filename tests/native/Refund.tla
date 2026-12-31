---- MODULE Refund ----
\* One refund request that the client resends when the reply is lost.
EXTENDS Naturals

CONSTANTS MaxSends, Dedupe
VARIABLES client, request, reply, sends, refunds
vars == <<client, request, reply, sends, refunds>>

Init ==
    /\ client = "ready"
    /\ request = FALSE
    /\ reply = "none"
    /\ sends = 0
    /\ refunds = 0

Send ==
    /\ client = "ready"
    /\ sends < MaxSends
    /\ client' = "waiting"
    /\ request' = TRUE
    /\ reply' = "none"
    /\ sends' = sends + 1
    /\ UNCHANGED refunds

\* Dedupe: the server remembers the refunded request and only answers again.
Process ==
    /\ request
    /\ request' = FALSE
    /\ refunds' = IF Dedupe /\ refunds > 0 THEN refunds ELSE refunds + 1
    /\ reply' = "sent"
    /\ UNCHANGED <<client, sends>>

Deliver ==
    /\ reply = "sent"
    /\ client' = "done"
    /\ reply' = "none"
    /\ UNCHANGED <<request, sends, refunds>>

Lose ==
    /\ reply = "sent"
    /\ client' = "ready"
    /\ reply' = "lost"
    /\ UNCHANGED <<request, sends, refunds>>

\* Intended end states, so that TLC reports only real deadlocks.
Finished ==
    /\ client = "done" \/ (client = "ready" /\ sends = MaxSends)
    /\ UNCHANGED vars

Next == Send \/ Process \/ Deliver \/ Lose \/ Finished

Spec == Init /\ [][Next]_vars

AtMostOnce == refunds <= 1
DoneMeansRefunded == client = "done" => refunds = 1
====
