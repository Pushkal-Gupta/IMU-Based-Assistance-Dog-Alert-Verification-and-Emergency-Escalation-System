# Submission guide

**Target journal:** *Biomedical Signal Processing and Control* (Elsevier), research article.

**Manuscript:** `paper/main.tex` (elsarticle, review mode with line numbers). `make paper` builds:

- `paper/build/main.pdf`;
- `paper/build/main-no-line-numbers.pdf`;
- `paper/build/supplement.pdf` (Supplementary material S1);
- `paper/build/highlights.txt`.

The pre-specified analysis plan is `docs/12-analysis-plan.md`, tag `analysis-plan-v1`.

---

## 1. Before you submit: author to-do list

### Must do

- **Confirm there is no parallel submission.** The earlier version of this work was prepared for MDPI *Sensors*. If it was submitted there, withdraw it before submitting here.
- **Get the dataset licence.** The figshare record (10.6084/m9.figshare.30022441) states no licence. Email the depositors (corresponding author of Brady et al. 2025) for:
  - written permission to reuse the data and redistribute derived artefacts;
  - the recording-to-dog mapping, which allows a true leave-one-dog-out analysis;
  - access to the 412.6 h of unlabelled wear data;
  - and tell them about the 51.2 Hz sampling rate and the gyroscope saturation.

  Then update the Data availability statement. The repository currently contains the raw `.pkl` files; decide whether to keep them (with permission) or replace them with a download script.
- **Generative-AI declaration.** It sits before the references in `main.tex`. Check that it describes your actual use, including in this revision, in Elsevier's wording (Guide for Authors, "Declaration of generative AI in scientific writing").
- **Check the live Guide for Authors.** We could not fetch it. Things to check:
  - word limit (main text here is about 6,500 words of prose plus four tables);
  - figure and table limits;
  - whether highlights are mandatory;
  - the reference style (elsarticle-num is used).

### Should do

- **Authorship.** Syamasudha Veeragandham is second and corresponding author; CRediT lists Supervision and Writing – review & editing. Confirm the roles with him.
- **Zenodo DOI** for a tagged release matching the manuscript. Add it to Data availability.
- **Suggested reviewers.** Name them yourself; do not suggest the source study's authors. Useful profiles:
  - wearable seizure-detection validation;
  - canine inertial sensing or animal–computer interaction;
  - inertial signal processing and orientation estimation.

## 2. Elsevier checklist

- [x] elsarticle class, `\journal{Biomedical Signal Processing and Control}`, numbered references (elsarticle-num)
- [x] Abstract ≤ 250 words (currently about 240); 7 keywords
- [x] Highlights: 5 bullets of ≤ 85 characters, generated from the numbers (`paper/scripts/make_highlights.py`)
- [x] CRediT statement, declaration of competing interest, funding, ethics statement, data availability, and the generative-AI declaration before the references
- [x] No MDPI/*Sensors* traces in the PDF
- [x] Every number is a `\R{}` macro; `paper/scripts/check_numbers.py` passes for the paper and the supplement
- [ ] Date the cover letter (`paper/cover_letter.md`); check its numbers against `generated/numbers.json`

### What to upload

1. The LaTeX sources:
   - `main.tex`, `references.bib`, `sections/`, `figures/`, `generated/`;
   - or the PDF, if the system asks for it.
2. `build/supplement.pdf`, and the CSV tables and TLA⁺ files in `supplementary/`.
3. `build/highlights.txt`.
4. The cover letter.

## 3. Likely reviewer questions

| Question | Where the answer is |
|---|---|
| "Was the turn-angle analysis tuned on the test data?" | §3.6: the plan was tagged before evaluation. The one exploratory probe is disclosed, and its point is reported only as secondary. Primary selection is nested. |
| "Comparable is not better." | §4.3 and §5.1: the wording follows the pre-specified decision rule. The claim rests on parameter count, stability, the strict-limit front and rotation invariance. |
| "Dogs circle before lying down." | §5.2, named as the main threat. The mitigations follow from the detector's structure. Only everyday wear can measure it. |
| "Clips are not continuous wear." | §3.1(iv) and §5.2: rates are interpreted as peri-alert rates, and the resolution floor is reported. |
| "Leave-one-group-out is not leave-one-dog-out." | §3.1(iii); dog mapping requested (future work 2). |
| "Simulation parameters are made up." | Table 2 labels them as assumptions. The requirement is reported over a 972-cell grid, and outcomes over a Latin hypercube with PRCC (§4.6, S4). |
| "Is the turn angle novel?" | No as an operation (cited in §2.3); the contribution is its application to the alert and the continuous evaluation. The ablation (Table 5) shows net integration, not the gravity projection, does the work. |
| "Forest grid chosen after a look?" | Disclosed in §3.6; extended-grid re-run in §4.3 leaves the decision unchanged. |
| "Declined suggestions" | Madgwick filter (removing gravity entirely changes little); gravity-aligned feature forest and angular-acceleration features (new detectors, out of the pre-specified comparison); inferring dog identity (unverifiable); synthetic time-varying rotation (bias bounded analytically, slip stated as untested); BCa intervals (≤5 events: exact intervals instead, L=5 descriptive). |
| "Hardware?" | Neither detector was measured on a worn collar (§5.2). The learned pipeline's host verification and its estimated ESP32 cost are in S5–S6. |

## 4. Reproducing everything

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-lock.txt
brew install tectonic ghostscript      # for the PDFs only
make all-research                       # about 25 min on 8+ cores
```

Download the dataset (figshare 30022441) into `spinning_dataset/` first.
