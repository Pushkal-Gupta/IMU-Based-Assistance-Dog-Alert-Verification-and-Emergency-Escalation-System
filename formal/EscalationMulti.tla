--------------------------- MODULE EscalationMulti ---------------------------
(***************************************************************************)
(* Concurrent alerts.  Escalation.tla checks one alert episode; this       *)
(* module checks two alerts of the same dog that overlap in time, sharing  *)
(* the one relay (the owner's phone), its network link, and its heartbeat. *)
(*                                                                         *)
(* escalation/engine.py keeps one independent ladder per alert, so the     *)
(* only couplings between alerts are the shared fate of the relay (it      *)
(* dies, restarts and partitions for all of them at once) and the          *)
(* heartbeat, which is per relay rather than per alert.  The question this *)
(* module answers is whether the watchdog can tell the alerts apart.       *)
(*                                                                         *)
(* The watchdog is the ladder-aware one.  OrphanMode says how it decides   *)
(* that a live relay has abandoned an alert:                               *)
(*   "None"  -- it does not (only silence counts);                         *)
(*   "Count" -- the heartbeat reports zero open alerts (the field the      *)
(*              relay sends today, open_alerts);                           *)
(*   "Ids"   -- the heartbeat's list of open alert ids omits this alert.   *)
(*                                                                         *)
(* Constants are scaled down to keep the state space tractable while       *)
(* preserving the shipped ratio T1 : T2 : W = 1 : 2 : 1.                   *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS T1, T2, W, MaxTime, RaiseBy, OrphanMode

ASSUME T1 > 0 /\ T2 > 0 /\ W > 0
ASSUME OrphanMode \in {"None", "Count", "Ids"}

Alerts   == {1, 2}
Pending  == {"PendingOwner", "PendingCaregiver"}
Terminal == {"AckOwner", "AckCaregiver", "Emergency", "Dismissed"}
None     == "None"
Never    == MaxTime + 1

VARIABLES
    now,
    st,            \* relay state per alert; "Unraised" or "Forgotten" too
    raisedAt,      \* when the relay raised each alert, or Never
    deadline,      \* relay deadline of each alert's current stage
    rcare, remerg, \* relay pages per alert
    careReachable, \* per alert: does the caregiver page get through?
    relayUp, netUp,
    synced,        \* per alert: has the backend heard of it?
    bst,           \* per alert: backend's last-known state, or None
    lastHB,        \* time of the last heartbeat received
    hbIds,         \* alert ids the last heartbeat listed as open
    bcare, bemerg, \* watchdog pages per alert
    bemergAt       \* when the watchdog paged the emergency contact, per alert

vars == << now, st, raisedAt, deadline, rcare, remerg, careReachable, relayUp,
           netUp, synced, bst, lastHB, hbIds, bcare, bemerg, bemergAt >>

Init ==
    /\ now = 0
    /\ st = [a \in Alerts |-> IF a = 1 THEN "PendingOwner" ELSE "Unraised"]
    /\ raisedAt = [a \in Alerts |-> IF a = 1 THEN 0 ELSE Never]
    /\ deadline = [a \in Alerts |-> IF a = 1 THEN T1 ELSE Never]
    /\ rcare = [a \in Alerts |-> 0] /\ remerg = [a \in Alerts |-> 0]
    /\ careReachable \in [Alerts -> BOOLEAN]
    /\ relayUp = TRUE
    /\ netUp \in BOOLEAN
    /\ synced = [a \in Alerts |-> FALSE]
    /\ bst = [a \in Alerts |-> None]
    /\ lastHB = 0
    /\ hbIds = {1}
    /\ bcare = [a \in Alerts |-> 0] /\ bemerg = [a \in Alerts |-> 0]
    /\ bemergAt = [a \in Alerts |-> Never]

Known(a)       == st[a] \in Pending \cup Terminal
RelayDue(a)    == relayUp /\ st[a] \in Pending /\ now >= deadline[a]
MirrorDue(a)   == Known(a) /\ (~synced[a] \/ (bst[a] \notin Terminal /\ bst[a] # st[a]))
SyncDue        == relayUp /\ netUp /\ (now > lastHB \/ \E a \in Alerts : MirrorDue(a))
Disowned(a)    == CASE OrphanMode = "None"  -> FALSE
                    [] OrphanMode = "Count" -> hbIds = {}
                    [] OrphanMode = "Ids"   -> a \notin hbIds
Abandoned(a)   == synced[a] /\ bst[a] \in Pending /\ (now - lastHB > W \/ Disowned(a))
WatchdogDue(a) == Abandoned(a) /\
                    \/ bst[a] = "PendingOwner" /\ now >= raisedAt[a] + T1
                    \/ bst[a] = "PendingCaregiver" /\ now >= raisedAt[a] + T1 + T2

Tick ==
    /\ now < MaxTime
    /\ \A a \in Alerts : ~RelayDue(a) /\ ~WatchdogDue(a)
    /\ ~SyncDue
    /\ now' = now + 1
    /\ UNCHANGED << st, raisedAt, deadline, rcare, remerg, careReachable, relayUp,
                    netUp, synced, bst, lastHB, hbIds, bcare, bemerg, bemergAt >>

(* The collar's gate fires again while the first alert may still be open. *)
Raise(a) ==
    /\ st[a] = "Unraised" /\ relayUp /\ now <= RaiseBy
    /\ st' = [st EXCEPT ![a] = "PendingOwner"]
    /\ raisedAt' = [raisedAt EXCEPT ![a] = now]
    /\ deadline' = [deadline EXCEPT ![a] = now + T1]
    /\ UNCHANGED << now, rcare, remerg, careReachable, relayUp, netUp, synced, bst,
                    lastHB, hbIds, bcare, bemerg, bemergAt >>

RelayTimer(a) ==
    /\ RelayDue(a)
    /\ IF st[a] = "PendingOwner"
         THEN /\ st' = [st EXCEPT ![a] = "PendingCaregiver"]
              /\ deadline' = [deadline EXCEPT ![a] = now + T2]
              /\ rcare' = [rcare EXCEPT ![a] = @ + 1]
              /\ UNCHANGED remerg
         ELSE /\ st' = [st EXCEPT ![a] = "Emergency"]
              /\ remerg' = [remerg EXCEPT ![a] = @ + 1]
              /\ UNCHANGED << deadline, rcare >>
    /\ UNCHANGED << now, raisedAt, careReachable, relayUp, netUp, synced, bst,
                    lastHB, hbIds, bcare, bemerg, bemergAt >>

OwnerResponds(a) ==
    /\ relayUp /\ st[a] \in Pending
    /\ \E o \in {"AckOwner", "Dismissed"} : st' = [st EXCEPT ![a] = o]
    /\ UNCHANGED << now, raisedAt, deadline, rcare, remerg, careReachable, relayUp,
                    netUp, synced, bst, lastHB, hbIds, bcare, bemerg, bemergAt >>

CaregiverResponds(a) ==
    /\ relayUp /\ st[a] = "PendingCaregiver" /\ careReachable[a]
    /\ st' = [st EXCEPT ![a] = "AckCaregiver"]
    /\ UNCHANGED << now, raisedAt, deadline, rcare, remerg, careReachable, relayUp,
                    netUp, synced, bst, lastHB, hbIds, bcare, bemerg, bemergAt >>

(* Mirror every alert the relay knows about, then heartbeat, in one step:  *)
(* the relay sends both through one in-order queue.                        *)
Sync ==
    /\ SyncDue
    /\ synced' = [a \in Alerts |-> synced[a] \/ Known(a)]
    /\ bst' = [a \in Alerts |->
                 IF Known(a) /\ bst[a] \notin Terminal THEN st[a] ELSE bst[a]]
    /\ lastHB' = now
    /\ hbIds' = {a \in Alerts : st[a] \in Pending}
    /\ UNCHANGED << now, st, raisedAt, deadline, rcare, remerg, careReachable,
                    relayUp, netUp, bcare, bemerg, bemergAt >>

Watchdog(a) ==
    /\ WatchdogDue(a)
    /\ IF bst[a] = "PendingOwner"
         THEN /\ bst' = [bst EXCEPT ![a] = "PendingCaregiver"]
              /\ bcare' = [bcare EXCEPT ![a] = @ + 1]
              /\ UNCHANGED << bemerg, bemergAt >>
         ELSE /\ bst' = [bst EXCEPT ![a] = "Emergency"]
              /\ bemerg' = [bemerg EXCEPT ![a] = @ + 1]
              /\ bemergAt' = [bemergAt EXCEPT ![a] = now]
              /\ UNCHANGED bcare
    /\ UNCHANGED << now, st, raisedAt, deadline, rcare, remerg, careReachable,
                    relayUp, netUp, synced, lastHB, hbIds >>

RelayDies ==
    /\ relayUp /\ relayUp' = FALSE
    /\ UNCHANGED << now, st, raisedAt, deadline, rcare, remerg, careReachable, netUp,
                    synced, bst, lastHB, hbIds, bcare, bemerg, bemergAt >>

(* The phone comes back having forgotten every alert it held in memory. *)
RelayRestarts ==
    /\ ~relayUp /\ relayUp' = TRUE
    /\ st' = [a \in Alerts |-> IF st[a] = "Unraised" THEN "Unraised" ELSE "Forgotten"]
    /\ UNCHANGED << now, raisedAt, deadline, rcare, remerg, careReachable, netUp,
                    synced, bst, lastHB, hbIds, bcare, bemerg, bemergAt >>

NetworkFlaps ==
    /\ netUp' = ~netUp
    /\ UNCHANGED << now, st, raisedAt, deadline, rcare, remerg, careReachable,
                    relayUp, synced, bst, lastHB, hbIds, bcare, bemerg, bemergAt >>

Next ==
    \/ Tick \/ Sync \/ RelayDies \/ RelayRestarts \/ NetworkFlaps
    \/ \E a \in Alerts : Raise(a) \/ RelayTimer(a) \/ OwnerResponds(a)
                         \/ CaregiverResponds(a) \/ Watchdog(a)

Spec == Init /\ [][Next]_vars

-----------------------------------------------------------------------------
\* Each alert the backend knew of is closed by someone within T1 + T2 + W + 1
\* of being raised, whatever happens to the shared relay.
BoundedResponseEach ==
    \A a \in Alerts :
        (synced[a] /\ now > raisedAt[a] + T1 + T2 + W + 1) =>
            ((relayUp /\ st[a] \in Terminal) \/ bst[a] \in Terminal)

\* No alert's caregiver tier is skipped.
NoPrematureEmergencyEach ==
    \A a \in Alerts : bemergAt[a] = Never \/ bemergAt[a] >= raisedAt[a] + T1 + T2

\* Per alert, no channel is paged twice by the same party.
AtMostOncePerChannelEach ==
    \A a \in Alerts : rcare[a] <= 1 /\ remerg[a] <= 1 /\ bcare[a] <= 1 /\ bemerg[a] <= 1

\* Witnesses: two alerts can be open together, and a restart can strand one
\* while the other is raised afterwards.
NeverTwoOpen == ~(st[1] \in Pending /\ st[2] \in Pending)
NeverForgottenThenRaised == ~(st[1] = "Forgotten" /\ st[2] \in Pending)
=============================================================================
