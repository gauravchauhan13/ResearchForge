# ResearchForge

See the [live test report](live-test-report.md) for the later production checks on Vercel and the manual testing questions.
## A record of how an ML result was produced

An engineering project report for students, researchers and reviewers.

### Abstract
A machine learning (ML) model score is easy to copy into a slide. Reconstructing which documents informed the model, which images were held out and which checkpoint produced that score is much harder. ResearchForge keeps these decisions together in a private project and exports the evidence for review.

A researcher starts with a goal and hardware limits, searches uploaded papers, inspects a dataset and freezes its partitions. An experiment records the exact split, code version and training parameters. Training runs externally. The user brings the result back and can compare the reported artifact hash with an actual file.

### What the project demonstrates
The RoadGuard case study follows three recorded object detection runs. One comparison looks better on average precision but worse on recall. A second uses a different test set. The stored split records explain why those distinctions matter.

> The central question is whether another person can trace a reported result back to the evidence and decisions behind it.

### Reading guide
Pages 2-3 explain the problem and architecture. Pages 4-6 follow the workflow from papers to portable evidence. Page 7 examines RoadGuard. Pages 8-9 cover validation, deployment and limitations.

## The problem and the design goals

### Where the research record breaks
Consider a student comparing two road damage detectors. A paper is saved in Downloads, annotations live in a ZIP, a notebook shuffles the images and a spreadsheet contains the final score. After a change to the labels, the notebook still runs. The old score may now refer to a different test population, even if the ZIP has the same filename.

A reviewer needs to know what changed. An engineer also needs to know whether a candidate could fit the target device. A single score cannot answer either question.

| Failure in a manual workflow | ResearchForge response |
| --- | --- |
| A claim loses its source | Keep the PDF, page text, citation and quoted evidence together. |
| A dataset is silently replaced | Identify the uploaded archive by its SHA-256 digest. |
| Copies appear on both sides of a split | Group identical image bytes and preserve assignments. |
| A result is attached to the wrong run | Validate identity fields against a registered specification. |
| An exported score lacks context | Preserve dated status changes, manifest revisions and checksum attempts. |

### Scope and success criteria
The primary user is a researcher working in an individual workspace. A reviewer can receive a portable bundle without receiving a database account. Success means the researcher can recover the inputs to a run, detect a mismatched import and explain what a reviewer can check independently.

The project deliberately leaves compute selection and training outside the web application. This lets the same workflow work with a local script, a university cluster or a hosted notebook.

## How the system fits together

### Architecture
The Next.js interface sends same-origin requests to FastAPI. FastAPI validates sessions, checks ownership and coordinates storage, retrieval and exports. In the Docker setup, Next.js forwards API routes internally. The repository also includes a separate Vercel routing configuration.

```text
Browser  -->  Next.js  -->  FastAPI  -->  SQLite / PostgreSQL
                               |
                               +-->  Research MCP  -->  page text
                               +-->  Optional model provider
Split + specification  -->  External run  -->  Result import
Manifest + checksums   -->  Evidence ZIP  -->  Offline review
```

### Data relationships
| Record | Relationship and purpose |
| --- | --- |
| Account and session | A cookie identifies a session. A project has one owning account. |
| Project and documents | A project groups PDFs. Each PDF has numbered pages that can be cited. |
| Dataset and split | A project holds archive versions. One version can have several assignments. |
| Experiment and result | An experiment references one split and accepts one result. Status history records user actions. |
| Revision and verification | A revision captures the registry at a point in time. Verification attempts belong to that revision. |

### Storage decision
SQLite keeps a small installation self-contained. The PostgreSQL adapter translates SQL parameters and handles database-specific migrations. The project stores uploaded PDFs and dataset archives in the database, so backups must include these large objects. The researcher retains trained model files separately.

## From a question to a research plan

### 1. Create a private workspace
Choose Sign up, enter a username and confirm the password. The API validates both credentials, creates an account and issues a session in one transaction. A failed session write rolls the account back. A successful registration starts with no projects, including when older projects have no owner.

Create a project with a goal and target device. Optional latency and model-size limits capture the intended operating conditions. For example, a target of 50 ms on a phone is a requirement to test later. Entering it does not measure inference speed.

### 2. Find the original evidence
Upload a PDF with selectable text. The API extracts each page and stores its number. SQLite uses a temporary project-specific full-text index and BM25 ranking when FTS5 is available. PostgreSQL and SQLite without FTS5 use a whole-word count. Ties use document and page order.

Search results include a filename, page number and excerpt. An image-only PDF may have no searchable text. A researcher should check the original page for qualifications, tables or figures that text extraction missed.

### 3. Ask a question and inspect the plan
The Research Model Context Protocol (MCP) tools provide read-only search and page access. The answer workflow retrieves up to three pages, sends bounded passages to a configured provider and checks returned quotes against the evidence. Missing evidence and provider failures have explicit statuses.

The planner records the goal and device constraints. Its critic checks source references and constraint coverage. It allows at most one revision. The saved trace makes the decision inspectable.

> A matching quote establishes that a passage exists. A researcher still needs to judge its relevance, context and scientific quality.

## Preparing data for a controlled run

### Supported inputs
| Input | Required structure | Review before splitting |
| --- | --- | --- |
| Classification ZIP | One folder per class with static JPEG or PNG images | Check the number of valid examples per class, corrupt files and duplicates. |
| YOLO detection ZIP | classes.txt, images/ and matching labels/ files | Check class order, normalized boxes, label coverage and negatives. |

Each detection row contains a zero-based class ID followed by center x, center y, width and height. The coordinates are relative to the image. An empty matching label explicitly records a negative image. A missing file leaves the annotation status uncertain.

### Two ways to create a split
Automatic splitting accepts a seed and proportions. It keeps byte-identical images together and aims to balance the groups. Tiny classes, duplicates and images with several labels can prevent an exact balance. Inspect actual counts before registering a run.

Fixed assignment import preserves an existing partition policy. The importer checks the dataset identity, coverage, overlap, label pairing and expected fingerprints. This supports a study that has already assigned related scenes to the same partition.

### Why a hash and a manifest are both needed
The archive hash identifies the original ZIP bytes. Repacking can change it even when the image pixels are unchanged. A manifest records the actual image assignments. Additional fingerprints distinguish changes in image bytes, labels, class order and partitions.

> Different photographs of the same road can have different hashes. Group by scene or route before freezing the test set when nearby frames are correlated. Keep the test set out of model selection.

## Registering and reviewing a result

### Before execution
Select a split and register a proposed experiment. Record the objective, task, model, code version, training seed and parameters. Export the experiment specification and split ZIP. Save an initial manifest revision so the intended setup remains visible after the run.

### During and after execution
Run the training code on the chosen external system. Use the training partition for fitting and validation for checkpoint selection. Reserve test data for the final assessment. Mark the run as running when work actually begins. Retain logs, environment details and original files.

The registry checks experiment ID, dataset hash, split ID, task and code version. It requires accuracy for classification or mAP at 0.50 for detection. An import leaves the status unchanged. Mark completion separately, save another revision and check the artifact bytes against the declared hashes.

| Evidence type | What a reviewer can conclude |
| --- | --- |
| Computed locally | Archive and partition fingerprints describe the registered inputs. A checksum match ties supplied bytes to a declared digest. |
| Declared by a user | The recorded repository, dependencies and hardware describe the intended or reported setup. |
| Reported externally | The submitted metrics and environment describe what the external run reported. |
| Checked offline | The validator checks consistency inside a portable evidence bundle. It cannot prove who produced the files or repeat the training. |

### Independent handoff
Download the evidence ZIP and run a trusted copy of apps/api/validate_evidence.py in an isolated Python interpreter. Keep the split, executable code, weights and logs available to anyone authorized to repeat the study.

## RoadGuard case study

The local registry contains three completed YOLO11n runs on RDD2022 India road damage imagery. Each used 640-pixel inputs, batch size 8, AdamW and a learning rate of 0.001. The class order was D00, D10, D20, D40. Both split manifests record seed 42.

### Recorded partitions
| Split | Train | Validation | Test | Test boxes |
| --- | --- | --- | --- | --- |
| 1 / grouped-v1 | 42 | 9 | 9 | 14 |
| 3 / roadguard-scene-v1 | 140 | 30 | 30 | 59 |

The 200-image cohort contains 319 boxes and 40 negative images. Its training partition has 57, 9, 61 and 82 boxes in class order. D10 has only nine training boxes, so a four-class aggregate can hide a serious class imbalance.

### Imported metrics in percent
| Cohort / epochs | mAP50 | mAP50-95 | Precision | Recall |
| --- | --- | --- | --- | --- |
| 60 / 10 | 0.893 | 0.296 | 0.057 | 25.000 |
| 60 / 50 | 2.062 | 0.509 | 27.141 | 4.167 |
| 200 / 50 | 7.428 | 1.698 | 37.651 | 7.754 |

The table uses the registry's reported metrics, following the notebook's test reporting convention. Fractions were multiplied by 100 once. For example, 0.074283 becomes 7.428%. mAP50 is mean average precision across classes at an overlap threshold of 0.50. mAP50-95 averages across stricter thresholds too.

On the same nine test images, the longer run gained 1.169 percentage points of mAP50 while recall fell by 20.833 points. This exploratory comparison also changes augmentation exposure. The larger cohort used a different test set, so its higher score cannot isolate the effect of dataset size.

> These records demonstrate traceability. They provide insufficient evidence for deployment as a road safety system.

## Verification and findings

### Software checks
| Check | Observed outcome |
| --- | --- |
| Python suite | 245 passed. One TestClient dependency deprecation warning. |
| Browser workflow | Two accounts registered. Password mismatch, duplicate username, sign-out, reload, re-entry and project isolation worked. |
| Registration failure | Tests verified that invalid requests leave no account and a failed session write rolls back registration. |
| Production frontend | Next.js completed its production compilation and route generation. |

### Retrieval evaluation
The evaluation command creates a temporary database and searches synthetic PDFs using the application retrieval code. Three queries have a known relevant document and page. A fourth checks that an absent term returns no results.

| Query | Expected page | Observed rank |
| --- | --- | --- |
| throughput | notes.pdf, page 3 | 1 |
| battery | results.pdf, page 2 | 1 |
| latency budget | results.pdf, page 1 | 2 |
| volcano | No match | Passed |

Recall@5 is the fraction of answerable queries with the expected page among the first five results. All three were found, giving 1.0000. Mean reciprocal rank averages one divided by the expected page's rank, with zero for a miss. Here (1 + 1 + 0.5) / 3 gives 0.8333. The no-match case is scored separately.

### Interpretation
The small fixture checks ranking and citation plumbing. It cannot estimate retrieval quality across scientific disciplines. Browser checks used temporary SQLite storage. Live PostgreSQL, Vercel hosting, external providers and new training runs were outside this verification.

## Operating the project

### Demonstration
Start the web and API services with Docker Compose. Open localhost:3000 and create two accounts in separate browser profiles. In the first, create a project, upload a searchable PDF and inspect a citation. In the second, confirm that opening the same project URL reveals no project.

Upload a small labeled ZIP, review its distribution and export a seeded split. Register a proposed experiment, save a revision and reload the page. This demonstrates the workflow without manufacturing a result. A configured provider is optional for search and required for generated answers and plans.

### Security and operational limits
Registration is open to anyone with network access. Use a restricted gateway for a private deployment. Serve the app over HTTPS, configure the exact public origin, rate-limit requests and keep provider keys server-side. Username availability is visible during registration. The application does not verify email addresses or provide password recovery.

Passwords use individual salts and PBKDF2. The database holds digests of session tokens. Browser sessions expire after 12 hours. The authorization boundary covers HTTP project routes. Protect direct database and local MCP access separately. Review provider data handling before sending confidential excerpts.

### Conclusion
ResearchForge makes a model comparison easier to challenge and repeat. The most valuable output is the connection between a claim, a data partition, an experiment and the files available for inspection. Further scientific confidence requires independent execution, broader labeled evaluation and measurements on the actual target device.

### Sources and reproducibility
This report uses the ResearchForge source tree, docs/reference.md, notebooks/researchforge.ipynb, the local RoadGuard registry's split summaries and imported results, and the current test and evaluation outputs. The registry was queried read-only. No credentials, raw images or trained checkpoints are included.

Recheck locally with python -m pytest -q and python -m apps.api.evaluate from the repository root. Run npm run build from apps/web. See README.md for deployment, backup and migration steps.
