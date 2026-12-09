<!-- Date it on the day you submit. Numbers below must match paper/generated/numbers.json after `make paper`; re-check them if any artifact is regenerated. -->

6 December 2026

The Editor\
*Biomedical Signal Processing and Control*

Dear Editor,

On behalf of both authors, I submit the manuscript **"Turn-angle detection of a trained assistance-dog alert from a collar IMU: continuous-recording evaluation against the false-alarm rate an escalation chain can tolerate"** for consideration as a research article.

Some assistance dogs are trained to alert to an oncoming seizure with a standardised double spin, and a recent study showed that a collar-mounted IMU can recognise it. A detector like this is useful only if its alarms can be acted on, so its false-alarm rate in continuous wear is what matters, and curated-clip evaluation does not measure it. This manuscript addresses that signal-processing question on the only public dataset.

The main contributions are:

- **A simple, physically motivated detector applied to the alert.** It integrates the angular rate about a causally estimated gravity direction and fires on the net heading change, an operation known from gait and turning analysis. It has two parameters and no learned weights, and it is invariant to a fixed mounting rotation without training data or augmentation. An ablation shows that integrating to a net turn, rather than motion vigour, is what separates the alert.
- **A pre-specified continuous-recording evaluation.** The analysis plan was committed and tagged before the evaluation was run. Every detector's operating point was selected by nested cross-validation on the streams, and uncertainty is reported with cluster-bootstrap and negative-binomial intervals.
  - The published pipeline's curated-clip recall of 0.896 falls to 0.641 of alert episodes at 27.3 false alarms per hour.
  - Selected for the same false-alarm limit, the turn-angle detector and a stream-selected forest are comparable by the pre-specified rule (0.692 against 0.577 episode sensitivity); with 0.55 h of exposure the comparison is underpowered, and the paper says so.
  - Under simulated collar rotation the turn-angle detector is unchanged, while the learned pipeline's sensitivity falls as low as 0.064.
- **A target the field can work towards.** From an owner → caregiver → emergency escalation model, we derive the false-alarm rate that keeps caregiver pages to one per week (a scenario target of about 0.023 per hour, 0.009–0.081 across the assumptions). We also show that the public data cannot resolve rates below 5.5 per hour, and that at least 130 hours of alarm-free wear would be needed to demonstrate the target.

We believe the work fits the journal's scope in wearable physiological and behavioural signal processing, robust event detection and the evaluation of assistive monitoring devices. The paper makes no clinical claim and states what has not been validated, including on-device performance and all-day wear. Every number, table and figure is regenerated from the public dataset by one command, and the code is public.

This manuscript has not been published and is not under consideration elsewhere. Both authors have approved the submission and declare no competing interests. The study is a secondary analysis of a publicly released dataset; no animals or human participants were involved, and the source study's ethics approvals are cited.

Yours sincerely,

Syamasudha Veeragandham (corresponding author)\
School of Computer Science and Engineering, Vellore Institute of Technology, Vellore 632014, Tamil Nadu, India\
syamasudha.v@vit.ac.in

on behalf of Pushkal Gupta (pushkal.gupta2023@vitstudent.ac.in) and Syamasudha Veeragandham
