<!-- Numbers below must match paper/generated/numbers.json; re-check them if any artifact is regenerated. -->

9 December 2026

The Editor\
*Results in Engineering*

Dear Editor,

On behalf of both authors, I submit the manuscript **"A collar-to-caregiver alert pipeline for assistance dogs: an embedded turn-angle detector, full-recording evaluation and a model-checked escalation ladder"** for consideration as a research article.

Some assistance dogs are trained to alert to an oncoming seizure with a standardised double spin, and a recent study showed that a collar-mounted IMU can recognise it offline. Turning that into a working system raises engineering questions that a classification score does not answer: whether the detector runs on a collar microcontroller as evaluated, how often it raises false alarms on full recordings and how quickly it fires, and whether the chain that escalates an alert from the owner to a caregiver and an emergency contact behaves correctly when a phone dies or the network fails. The manuscript answers these for one end-to-end design, on the only public dataset (78 recordings, 135 cued spins, six dogs).

The main contributions are:

- **Net-turn detection, evaluated and embedded.** The detector integrates angular rate about a causally estimated vertical and fires on the net turn. It has two parameters and no learned weights. An ablation shows that integration to a net turn is what discriminates; the gravity projection adds nothing measurable on these data. On identical inputs, its float32 C core raises the same alerts as the Python reference on all 78 recordings (largest turn-angle difference 4.4 × 10⁻⁴ degrees), keeps its accumulators accurate over a 24-h replay, and needs 1,364 bytes of state. Both detectors are estimated to use under 1% of the ESP32's processor time (turn angle at most 0.013%, forest 0.46–0.94%). These costs are measured on the host and estimated from compiled code; the turn-angle build has not been run on a board, and the paper says so.
- **A full-recording (stream) evaluation.** The analysis plan was tagged before the evaluation was run, after an exploratory look at the same data that the paper discloses, and every operating point was selected by nested cross-validation on the streams. The published pipeline's curated-clip recall of 0.896 falls to 50 of 78 alert episodes at 27.3 false alarms per hour (FA/h) on full recordings. At the primary limit the turn-angle detector (54 of 78 episodes, 7 false alarms) and a stream-selected forest (45 episodes, 5 false alarms) are comparable by the plan's rule, and not distinguishable over 0.55 h of spin-free exposure. We report the comparison per session, including the session in which the turn-angle detector was worse on both counts, and over 10 forest seeds, including the one seed for which the plan's sensitivity condition failed.
- **A model-checked escalation ladder.** The owner → caregiver → emergency-contact ladder and its backend watchdog were specified in TLA⁺ and checked under phone death, restarts and network partitions (40 TLC checks). Model checking exposed two watchdog design flaws, which we fixed: the watchdog could skip the caregiver, and a restarted phone could strand an alert. Property-based tests (10,000 executions per property) and a randomised conformance test of the Java backend (12,000 fault schedules) link the model to the code.
- **Latency and a false-alarm budget.** The detector fires a median 2.6 s after spin onset. Through the real escalation engine, with stated assumptions about human response, the chain's outcome is bounded by detector sensitivity rather than by the ladder. In an assumed-behaviour scenario, keeping caregiver pages to one per week corresponds to about 0.023 FA/h (0.009–0.081 across the assumptions); the public data cannot resolve rates below 5.5 FA/h, and demonstrating the target needs at least 130 hours of alarm-free wear.

We believe the work suits *Results in Engineering* as a systems-engineering study that combines embedded signal processing, statistical evaluation and formal verification in one safety-relevant pipeline. The paper makes no clinical claim. It states what has not been validated, including on-device performance, all-day wear and the human-response parameters, and it uses "comparable" and "not distinguishable", not "better", throughout. Every number, table and figure is regenerated from the public dataset by one command, and the code is public.

This manuscript has not been published and is not under consideration elsewhere. Both authors have approved the submission and declare no competing interests. The study is a secondary analysis of a publicly released dataset; no animals or human participants were involved, and the source study's ethics approvals are cited.

Yours sincerely,

Syamasudha Veeragandham (corresponding author)\
School of Computer Science and Engineering, Vellore Institute of Technology, Vellore 632014, Tamil Nadu, India\
syamasudha.v@vit.ac.in

on behalf of Pushkal Gupta (pushkal.gupta2023@vitstudent.ac.in) and Syamasudha Veeragandham
