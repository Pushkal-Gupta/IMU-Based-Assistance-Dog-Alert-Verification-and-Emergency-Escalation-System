<!-- Date it on the day you submit, then paste into the MDPI submission system or export to PDF. -->

[Date]

The Editor-in-Chief
*Sensors*, MDPI

Dear Editor,

I submit the manuscript **"Closing the Loop on Assistance-Dog Seizure Alerts: An IMU Collar with Streaming Verification, Model-Checked Escalation and a Quantified False-Alarm Requirement"** for consideration as an Article in *Sensors*.

Trained seizure-alert assistance dogs signal an oncoming seizure. Recent work published in MDPI *Animals* showed that a collar-mounted inertial sensor can detect such a trained alert, but it stopped at detection. The situation the dog is trained for is one in which the owner may be unable to perceive the alert. This manuscript builds and evaluates the missing half: a streaming verification gate on an ESP32 collar, an owner → caregiver → emergency escalation ladder on the owner's phone, and a backend watchdog. I evaluate the complete chain with methods chosen to expose its weaknesses, and the results include a negative one.

The main findings are:

- **Continuous-recording evaluation exposes what curated clips hide.** On continuous recordings the detector raises 28.6 false alarms per hour with a 60 s refractory period and 60.4 without one; the curated-clip protocol used in prior work agrees with the first figure but cannot detect the second, because a clip can hold at most one alarm.
- **Model checking found real defects, and the fixes are in production code.** TLA⁺ specifications checked with TLC cover phone failure and restart, network partitions and two concurrent alerts (40 checks, up to 8.7 million states). They exposed two watchdog design flaws: it bypasses the caregiver when the phone fails, and it strands an alert when the phone restarts. Both are fixed in the production Java backend and re-checked. A conformance test over 12,000 random fault schedules ties the backend to the model's properties, and property-based tests tie the relay's engine to them. Checking the model against the code also found three integration bugs, one of which had silently degraded the watchdog to a 600 s fallback.
- **The required false-alarm rate is now quantified.** A Monte-Carlo simulation that drives the real escalation engine derives the false-alarm rate needed to keep the burden on caregivers acceptable: about three orders of magnitude below the rate I measure. I propose it as a concrete target for this application.

The detection firmware also runs on a bench ESP32 prototype, on which the full alert path from collar to caregiver dashboard was exercised; I report its flash and RAM footprint, and I am explicit that on-device latency, power and detection were not measured.

I believe the work suits *Sensors* because it combines wearable inertial sensing, embedded machine learning and dependable IoT system design, with a fully reproducible pipeline: every number and figure in the manuscript is regenerated from the public dataset by one command. The paper makes no clinical claims and states plainly what has not been validated, including on-device execution and all-day wear.

This manuscript has not been published and is not under consideration elsewhere. I am the sole author, I have approved the submission, and I declare no conflicts of interest. The study is a secondary analysis of a public, de-identified dataset, and no animals or humans were involved. In line with MDPI policy, I disclose that a large language model assisted with software implementation, reference verification and drafting, as described in the Materials and Methods and Acknowledgments. I verified all content and take full responsibility for it.

Code, the formal specification, the simulation and all artifacts are publicly available at https://github.com/Pushkal-Gupta/IMU-Based-Assistance-Dog-Alert-Verification-and-Emergency-Escalation-System.

Yours sincerely,

Pushkal Gupta (sole and corresponding author), School of Computer Science and Engineering, Vellore Institute of Technology, Vellore 632014, Tamil Nadu, India; pushkal.gupta2023@vitstudent.ac.in; ORCID 0009-0004-7032-6847
