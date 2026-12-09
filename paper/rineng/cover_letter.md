<!-- Numbers below must match paper/generated/numbers.json; re-check them if any artifact is regenerated. -->

9 December 2026

The Editor\
*Results in Engineering*

Dear Editor,

On behalf of both authors, I submit the manuscript **"A verified collar-to-caregiver alert pipeline for assistance dogs: an embedded turn-angle detector, continuous-recording evaluation and a model-checked escalation ladder"** for consideration as a research article.

Some assistance dogs are trained to alert to an oncoming seizure with a standardised double spin, and a recent study showed that a collar-mounted IMU can recognise it offline. Turning that into a working system raises engineering questions that a classification score does not answer: whether the detector runs on a collar microcontroller exactly as evaluated, how often it raises false alarms in continuous wear and how quickly it fires, and whether the chain that escalates an alert from the owner to a caregiver and an emergency contact behaves correctly when a phone dies or the network fails. The manuscript answers these for one end-to-end design, on the only public dataset (78 recordings, 135 cued spins, six dogs).

The main contributions are:

- **An embedded detector with verified parity and quantified cost.** The detector integrates angular rate about a causally estimated vertical and fires on the net turn. It has two parameters and no learned weights. Its float32 C port gives the same votes, alerts and scored outcomes as the Python reference on all 78 recordings (largest turn-angle difference 4.4 × 10⁻⁴ degrees), stays accurate over 24 h of continuous running, needs 1,364 bytes of state, and is estimated to cost 36–241 times fewer ESP32 cycles than the random-forest pipeline. These costs are measured on the host and estimated from compiled code; the build has not been run on a board, and the paper says so.
- **A pre-specified continuous-recording evaluation with a repeatability check.** The analysis plan was tagged before the evaluation was run, and every operating point was selected by nested cross-validation on the streams. The published pipeline's curated-clip recall of 0.896 falls to 0.641 of alert episodes at 27.3 false alarms per hour (FA/h) in continuous recordings. At the primary limit the turn-angle detector (0.692 at 12.8 FA/h) and a stream-selected forest (0.577 at 9.1 FA/h) are comparable by the pre-specified rule, on 7 against 5 false alarms over 0.55 h, so the comparison is underpowered. Across 10 forest seeds and 20 bootstrap seeds the verdict never changed. The published forest seed was a weak draw, so we report the median sensitivity difference over seeds (0.090) as the better estimate, not the published 0.115.
- **A formally model-checked escalation ladder.** The owner → caregiver → emergency-contact ladder and its backend watchdog were specified in TLA⁺ and checked under phone death, restarts and network partitions (40 TLC checks). Model checking exposed two watchdog design flaws, which we fixed and verified: the watchdog could skip the caregiver, and a restarted phone could strand an alert. Property-based tests (10,000 executions per property) and a randomised conformance test of the Java backend (12,000 fault schedules) link the model to the code.
- **End-to-end latency and a false-alarm budget.** The detector fires a median 2.6 s after spin onset, during or just after the first spin in 91% of the episodes it detects. Through the real escalation engine, with stated assumptions about human response and an incapacitated owner, 0.992 of detected episodes and 0.687 of all episodes reached an acknowledged page within 300 s, so the detector's sensitivity dominates. Keeping caregiver pages to one per week requires about 0.023 FA/h (0.009–0.081 across the assumptions). The public data cannot resolve rates below 5.5 FA/h, and demonstrating the target needs at least 130 hours of alarm-free wear.

We believe the work suits *Results in Engineering* as a systems-engineering study that combines embedded signal processing, statistical evaluation and formal verification in one safety-relevant pipeline. The paper makes no clinical claim. It states what has not been validated, including on-device performance, all-day wear and the human-response parameters, and it uses "comparable", not "better", throughout. Every number, table and figure is regenerated from the public dataset by one command, and the code is public.

This manuscript has not been published and is not under consideration elsewhere. Both authors have approved the submission and declare no competing interests. The study is a secondary analysis of a publicly released dataset; no animals or human participants were involved, and the source study's ethics approvals are cited.

Yours sincerely,

Syamasudha Veeragandham (corresponding author)\
School of Computer Science and Engineering, Vellore Institute of Technology, Vellore 632014, Tamil Nadu, India\
syamasudha.v@vit.ac.in

on behalf of Pushkal Gupta (pushkal.gupta2023@vitstudent.ac.in) and Syamasudha Veeragandham
