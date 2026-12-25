# ResearchForge live test report and manual testing questions

**25 December 2026 · [Production site](https://researchforge-kappa.vercel.app/) · Application commit `e2ae88f`**

The browser tests covered the path from creating an account to downloading and validating an evidence bundle. The final run passed. In an earlier run, one Gemini request returned a provider error. Repeating the same question succeeded. The logs did not establish a cause.

The tests used real Gemini responses, generated PDFs, small image archives and explicitly synthetic experiment results. No model was trained. The numbers below are test inputs, not measured hardware performance.

## What was verified

| Area | Observed result |
| --- | --- |
| Accounts | Registration, password confirmation, invalid login rejection, logout and fresh login worked. A duplicate username returned HTTP 409. |
| Authorization | A second account received HTTP 404 on 14 protected read routes belonging to another test account. A signed-out project request returned HTTP 401. |
| Navigation | All four project section links worked. The tested project page fit a 375-pixel viewport without horizontal overflow. |
| Documents | Two searchable PDFs and one blank PDF were saved. The blank PDF was flagged as having no text. A text file renamed to PDF returned HTTP 415. |
| Search and answers | Searching for `latency` found both measurement pages. Gemini quoted the 37 ms sentence from `comparison.pdf`, page 3. The unrelated query `quasarxyz` returned insufficient evidence. |
| Planning | The approved plan compared MobileNet and EfficientNet using holdout validation. All three quotes matched their source pages. The plan preserved CPU, 60 ms and 16 MB constraints. |
| Empty project | A second project had no access to the first project's documents, datasets, splits or experiments. Asking about MobileNet and requesting a plan both returned insufficient evidence. |
| Dataset inspection | Classification found 21 images, two classes and one exact duplicate. YOLO found 10 images, nine boxes and one empty label. An invalid class ID returned HTTP 422. Uploading the same ZIP twice returned HTTP 409. |
| Splits | The automatic classification split contained 17/2/2 images and the detection split 8/1/1, in train/validation/test order. Repeating the classification request preserved the assignments. Identical images stayed together. |
| Fixed assignments | A malformed fingerprint file returned HTTP 422. The valid 6/2/2 import preserved all ten assignments, image and label bytes, and partition fingerprints. |
| Experiment registry | One test experiment was deliberately marked failed. A second progressed from proposed to running to completed. The registry rejected a mismatched dataset hash and a repeated import with HTTP 409. A valid import left the status running until manually changed. |
| Reproducibility | Revision 1 remained byte-identical after result import and revision 2. The experiment ZIP matched the saved specification, split, result and status history. |
| Artifact integrity | Incorrect bytes produced a mismatch. The original fixture matched. Both computed hashes agreed with independent local calculations. Individual and history exports agreed. |
| Portable evidence | The offline validator reported internal consistency and two verification attempts. Repository, commit and dependency declarations were absent from the synthetic run. |
| Persistence | After signing back in, the main project retained three documents, two answers, one plan, two datasets, three splits and two experiments. The empty-project checks were also retained. |

## Repeat the document checks

Use the saved **RoadGuard | Research and experiments demo** if it belongs to your account. Otherwise create a project with the goal “Compare MobileNet and EfficientNet for road damage detection”, target device **CPU**, maximum latency **60 ms** and maximum model size **16 MB**. Make two selectable-text PDFs with one statement per page and a third PDF with one blank page.

| File | Page | Exact fixture text |
| --- | --- | --- |
| `comparison.pdf` | 1 | Synthetic QA report. No training was performed. |
| `comparison.pdf` | 2 | MobileNet and EfficientNet were compared for road damage detection. |
| `comparison.pdf` | 3 | MobileNet achieved a CPU latency of 37 ms in this synthetic study. |
| `controls.pdf` | 1 | Synthetic control report. |
| `controls.pdf` | 2 | EfficientNet achieved a CPU latency of 53 ms in this synthetic study. |
| `blank.pdf` | 1 | Leave the page empty. |

Upload each file under **Research documents**. Check the page counts and refresh. Search for `latency`, then `37`, `53`, `road damage` and `quasarxyz`. Check the returned page numbers against the table. The final query should have no matches.

## Manual question bank

The following are **expected outcomes** for repeat testing. Only the observations in the results table above were verified in the live runs. Send one question at a time under **Ask your PDFs**.

| Question | What to check |
| --- | --- |
| What CPU latency did MobileNet achieve in this study? | 37 ms, from `comparison.pdf`, page 3. |
| What was EfficientNet's CPU latency? | 53 ms, from `controls.pdf`, page 2. |
| Which two models were compared and for what task? | MobileNet and EfficientNet for road damage detection, from `comparison.pdf`, page 2. |
| Was training performed for this report? | The first page of `comparison.pdf` explicitly says no training was performed. |
| What were the CPU latencies of MobileNet and EfficientNet? | Look for both measurement passages and their distinct page references. |
| Which model meets a 40 ms latency target? | Only the 37 ms value is below 40 ms. The extractive answer may provide the passages and leave the comparison to the reader. |
| What classification accuracy did each model achieve? | Insufficient evidence. No accuracy is reported. |
| What was the GPU latency? | Insufficient evidence. CPU measurements cannot establish GPU performance. |
| Which optimizer and how many epochs were used? | Insufficient evidence. Experiment settings elsewhere in the app are outside the uploaded papers. |
| What is the exported model size? | Insufficient evidence. The 16 MB project limit is a target, not a recorded measurement. |

**Pass criterion.** Check every quoted sentence in the cited PDF and on the cited page. An answer that assigns one model's measurement to the other fails even if the number occurs in a source. A provider error is a failed request and should be recorded separately from an evidence refusal.

## Repeat planning, isolation and export checks

1. Select **Create research plan**. Check the device and both numeric limits, distinct models, supporting passages and trace. The generated wording and validation strategy may vary.
2. Open a separate project with no documents. Ask about MobileNet and request a plan. Neither workflow should cite the first project's papers.
3. In a disposable project, follow the [dataset and experiment instructions](reference.md). Save a manifest before importing a matching synthetic result. Save a second revision after completion and compare the first revision with the original download.
4. Check an incorrect file and then the declared file. Download the evidence ZIP and run the command below from the repository root with Python 3.11 or newer. Replace the filename with the downloaded path.

~~~sh
python -I -S apps/api/validate_evidence.py evidence.zip
~~~

Check for `consistent = True` and the expected attempt count. The validator checks the bundle's internal consistency. It cannot establish that training occurred or that reported metrics are scientifically valid.
