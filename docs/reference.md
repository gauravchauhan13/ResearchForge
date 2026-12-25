# ResearchForge reference

See the [release guide](../README.md) for Docker deployment and the demo. Run local commands from the repository root.

## Accounts and project access

Choose **Sign up** on the sign-in page. Usernames are case-insensitive and accept 1-64 ASCII letters, digits, dots, underscores or dashes. Confirm a 12-256 character password. A successful registration starts a session and opens a private workspace.

The browser posts only username and password as JSON to `/api/auth/signup` (FastAPI `POST /auth/signup`). Success returns 201 with a username and session cookie. Duplicate names return 409, invalid credentials 422, untrusted browser origins 403 and requests over 4096 bytes 413. No web registration can claim legacy projects. Restrict public access and rate-limit sign-up at the proxy if needed.

Administrators can also create accounts from the repository root. The password prompt is hidden.
For an existing single-owner registry, run the following once as the administrator after backing up the database.
The flag assigns **all unowned projects** to this account. Omit it on shared databases unless that is intended.

~~~powershell
.\.venv\Scripts\python.exe -m apps.api.auth owner --claim-legacy
~~~

For each additional account run `python -m apps.api.auth username` in the activated environment.
Use a password of 12-256 characters.
Existing unassigned projects stay private. Every new project belongs to its creator.
The API returns 401 for missing sessions and 404 for another account's project.

Sign in at the web address below. Sessions expire in 12 hours. Sign out to revoke the current session.
For deployment, keep FastAPI on loopback behind Next.js, terminate HTTPS at a trusted proxy, set
`RESEARCHFORGE_ORIGIN` in the API environment to the exact HTTPS web origin without a trailing slash,
and disable caching of API responses. The local defaults accept localhost and 127.0.0.1 on port 3000.
Protect the SQLite file, backups, local shell and stdio MCP servers as administrator resources.
Local filesystem and stdio access bypass the HTTP account boundary.

Before using the local PowerShell API examples below, establish a session in that shell.

~~~powershell
$login = Get-Credential -Message 'ResearchForge account'
$body = @{username=$login.UserName; password=$login.GetNetworkCredential().Password} | ConvertTo-Json
try {
    Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8000/auth/login' -ContentType 'application/json' -Body $body -SessionVariable session
} finally {
    Remove-Variable login, body
}
~~~

## Project constraints

Create, list and open projects through Next.js and FastAPI. Each project records a research goal and the constraints to use when evaluating candidate models.

| Field | Meaning | Accepted values |
| --- | --- | --- |
| `target_device` | Hardware the model should run on, such as a Pixel 8 | Required for new projects, 1–100 characters after trimming whitespace |
| `max_latency_ms` | Maximum inference time in milliseconds | Optional positive number |
| `max_model_size_mb` | Maximum model size in megabytes | Optional positive number |

Both limits accept decimals. Leave either field blank for **No limit**. API clients can omit that field or send JSON `null`. These values record targets for future evaluation.

## Inspect image datasets

Install the updated Python requirements (including Pillow) and restart FastAPI and Next.js. Open a project, choose **Image classification** or **Object detection (YOLO)** under **Image datasets**, select a ZIP and click **Inspect and save dataset**. Inspection runs during the request. Reload the project to see saved versions, newest first.

### Image classification

Put each class folder directly at the archive root. Each image path has exactly two components, such as `cats/01.jpg`. An example ZIP contains these entries.

```text
cats/01.jpg
cats/02.png
dogs/01.jpeg
dogs/02.jpg
```

On Windows, if `E:\Samples` contains just the two class folders, create the ZIP in PowerShell with

```powershell
Compress-Archive -Path E:\Samples\cats,E:\Samples\dogs -DestinationPath E:\Samples.zip
```

### YOLO object detection

For RoadGuard, put these entries directly at the root of the ZIP. The two folders are flat. Each image needs a corresponding lowercase `.txt` file with exactly the same stem and capitalization. Each image stem must be unique even across different extensions or capitalization.

```text
classes.txt
images/road_01.jpg
images/road_02.png
labels/road_01.txt
labels/road_02.txt
```

Use UTF-8 text. In `classes.txt`, list one nonblank class per line. The first line has ID 0. For example, these lines assign 0 to cracks and 1 to potholes.

```text
crack
pothole
```

Each nonblank label row specifies one bounding box in the order `class_id center_x center_y width height`, separated by whitespace. For example, `labels/road_01.txt` can contain these two objects.

```text
0 0.30 0.50 0.20 0.40
1 0.75 0.80 0.30 0.20
```

Use an integer ID from the class list. Normalize horizontal values by image width and vertical values by image height, measured from the top left. Write ordinary unsigned decimals from 0 to 1 with up to 20 fractional digits. Width and height must be positive. All four edges must stay inside the image, including boxes touching its boundaries.

**An image with no objects needs an empty label file.** For example, leave `labels/road_02.txt` empty for a clear road. Blank lines are ignored. Each text file may be up to 1 MiB. Use 1–1,000 unique class names ignoring case, each up to 100 characters.

The summary counts all images and reports corrupt images and byte-identical valid copies separately. Class counts measure annotated boxes, including annotations for corrupt or duplicate images. Classes with zero boxes remain visible. Missing, invalid or unmatched labels return HTTP 422 with an unsaved inspection report and up to ten diagnostics. An invalid label file contributes no boxes. Correct the ZIP and submit it again.

### Shared limits and storage

Use static JPEG or PNG files with matching extensions (`.jpg`, `.jpeg`, `.png`). Keep class capitalization consistent. Omit wrapper folders, split subfolders, extra metadata files, links and hidden system files. Use standard stored or deflated ZIP entries without encryption. The API checks every entry before decoding images. It rejects unsafe paths, duplicate paths ignoring case, unsupported extensions, empty archives and empty class folders. It reads members in memory without extracting paths to disk. Both declared sizes and actual expanded bytes count toward the limit, including detection text files.

| Limit | Maximum |
| --- | --- |
| ZIPs per request | 1 |
| Original ZIP size | 8 MiB classification, 12 MiB detection |
| Total expanded file size | 32 MiB |
| ZIP entries including explicit folders | 512 |
| Pixels per image | 16 million |
| Combined pixels | 128 million |

Pillow checks image structure and decodes the pixels. Unreadable files with supported image extensions count as corrupt. A damaged ZIP fails the whole request. The classification table shows valid and corrupt counts separately. Valid totals include duplicates. For each SHA-256 hash of valid image file bytes, every copy after the first counts as one duplicate, even across classes. Re-encoded images with different bytes do not match. Inspection leaves all files unchanged.

Send the multipart field `dataset_type` as `classification` or `detection`. Omitting it defaults to classification. New summaries store their type in SQLite, and earlier summaries display as classification without rewriting existing archives.

`POST /projects/{project_id}/datasets` takes the ZIP in the multipart `file` field. FastAPI saves the original ZIP bytes, filename, summary and full SHA-256 archive version together in the local SQLite `datasets` table. The table is created at startup. Re-uploading the exact ZIP to the same project returns HTTP 409. Repacking can change the version even if the pictures are identical. `GET /projects/{project_id}/datasets` returns project summaries without archive bytes. The page displays the first 12 version characters.

Each saved version uses local disk space. This feature is for small samples and does not train models, export data or contact Kaggle.

### Prepare a RoadGuard pilot from RDD2022 India

Use the [official India-only archive](https://bigdatacup.s3.ap-northeast-1.amazonaws.com/2022/CRDDC2022/RDD2022/Country_Specific_Data_CRDDC2022/RDD2022_India.zip) listed by the [RDD2022 authors](https://github.com/sekilab/RoadDamageDetector#dataset). Keep the original ZIP outside Git. The converter works offline and expects the India ZIP with `train/images/India_######.jpg` and `train/annotations/xmls/India_######.xml` under a common optional wrapper. Supply an authorized local copy if the public link is unavailable. The unlabelled challenge test images are never used.

From PowerShell in `E:\ResearchForge`, with the project virtual environment installed, put `RDD2022_India.zip` in `E:\ResearchForgeData\RDD2022-India`. The following command fetches only the audit CSV if missing, then converts the local archive.

```powershell
$dir = 'E:\ResearchForgeData\RDD2022-India'
$manifest = Join-Path $dir 'P23_RDD2022_INDIA_AUDIT_MANIFEST.csv'
if (!(Test-Path -LiteralPath $manifest)) {
    Invoke-WebRequest -UseBasicParsing -Uri 'https://raw.githubusercontent.com/gauravchauhan13/RoadGuard-Project23/e116d633ebda77add63dba0755975c9e09362771/data/manifests/P23_RDD2022_INDIA_AUDIT_MANIFEST.csv' -OutFile $manifest
}
.\.venv\Scripts\python.exe -m apps.api.rdd_pilot --archive "$dir\RDD2022_India.zip" --manifest $manifest --output "$dir\roadguard-pilot.zip"
```

The CLI pins the raw [audit manifest](https://github.com/gauravchauhan13/RoadGuard-Project23/blob/e116d633ebda77add63dba0755975c9e09362771/data/manifests/P23_RDD2022_INDIA_AUDIT_MANIFEST.csv) by SHA-256. Keep its original bytes. Following the [RoadGuard audit](https://github.com/gauravchauhan13/RoadGuard-Project23/blob/e116d633ebda77add63dba0755975c9e09362771/docs/PHASE8A_DATA_QUALITY_REPORT.md), only historical train rows with quarantine explicitly false qualify. Rank by SHA-256 of `42:<sample_id>`. Pick ten distinct positives per class, rarest class first, then ten additional positives and ten genuinely empty images. The four IDs in order are D00, D10, D20, D40. All target boxes on each chosen image are retained. Ignore D44, D01, D43, D11 and D50 and exclude non-target-only images. The documented D0w0 correction applies only to India_006389, which remains quarantined.

The tool checks for every audited training pair in the ZIP index and reads only selected pairs for conversion. It compares decoded JPEG dimensions and XML object counts with the manifest. It validates box edges without clipping, normalizes endpoints to ten decimal places, then calculates centers and sizes. It checks the resulting ZIP against ResearchForge upload limits and rejects corrupt or duplicate images. The archive hash records the supplied bytes and does not authenticate the source.

Upload **only** `roadguard-pilot.zip` as **Object detection (YOLO)**. Keep `roadguard-pilot.provenance.json` beside it for the source references, hashes, selection, exclusions and inspection summary. Existing outputs are never overwritten. The expected pilot has 60 images and 112 target boxes according to the manifest. Save a new 70/15/15 split with seed 42 and check class coverage before registering the experiment. This small, deliberately balanced pilot tests the workflow and cannot estimate real-world defect prevalence.

For a separate 200-image cohort, reuse the same verified inputs and an unused output directory.

```powershell
New-Item -ItemType Directory -Path "$dir\RoadGuard-200"
.\.venv\Scripts\python.exe -m apps.api.rdd_pilot --archive "$dir\RDD2022_India.zip" --manifest $manifest --size 200 --output "$dir\RoadGuard-200\roadguard-200.zip"
```

The converter reconstructs and excludes the original 60 IDs. From eligible historical training rows ranked by SHA-256 of `42:sample_id`, it reserves distinct images in order for D10 (30), D00 (40), D20 (40) and D40 (40), then takes 10 additional positives and 40 clean negatives. Multi-class images can increase actual class counts. The provenance JSON lists each selection reason and every excluded audit ID. The larger detection upload budget accommodates the JPEGs while preserving the expanded-byte, entry and pixel limits.

Save a 70/15/15 split with seed 42. Before training, retain the exported ZIP and SHA-256 of its exact `manifest.json` bytes outside Git. Reuse that assignment, select checkpoints on validation and reserve test for final evaluation.

## Split and export a saved dataset

Restart FastAPI to create the `dataset_splits` table. On a project with a saved dataset, open **Dataset splits**, choose the archive version and enter an integer seed and train, validation and test proportions. The defaults are 42 and 0.8 / 0.1 / 0.1. Each proportion must be between 0 and 1 and the sum must be 1 (tolerance 1e-12). Zero disables that partition. Seeds must fit within the JavaScript safe integer range.

Choose **Create split**, review the actual counts and warnings, then select **Download split ZIP**. The original archive and inspection remain unchanged. Repeating the same request reuses its saved manifest. Change the seed or proportions to save another configuration. A different seed can produce the same assignment on small datasets.

### Assignment rules

1. Recheck the archive hash and image validity. Exclude corrupt images and their labels. Reject a dataset with no usable images. Group all copies of each valid image by SHA-256 of its bytes, including copies across classes. Copies stay together and retain their labels.
2. Process larger groups first. Break equal-size ties using a SHA-256 hash of the seed and image digest. For each group, prefer a partition that reduces the combined squared deviation from the requested overall and per-class image counts. Each term is scaled by the corresponding population. Equal scores favor train, validation, then test.
3. Reserve remaining groups for empty requested partitions and prioritize missing class coverage when enough independent groups exist. With three active partitions a class needs at least three distinct image hashes to appear in all three. Check warnings for classes with missing coverage, including declared classes with zero usable images.

For classification, the summary counts images per class. For detection, each image contributes once to each class it contains. The report also counts every bounding box. Images with empty label files count toward image totals. One image can contain several classes and many boxes, so class image totals can overlap. Balancing uses class presence, not box frequency. Grouping and coverage take priority over exact proportions. The greedy assignment cannot guarantee ideal balance, resolve conflicting annotations or identify visually similar images with different bytes.

### Local ZIP layout

Every export includes `classes.txt` and `manifest.json`. The manifest records the source archive SHA-256, algorithm version, dataset type, seed, proportions, class order, actual distributions, warnings, excluded image paths and assignments with original paths, image hashes and output paths.

| Type | Example exported paths |
| --- | --- |
| Classification | `train/cats/a.jpg`, `validation/dogs/b.png`, `test/cats/c.jpg` |
| Detection | `images/train/a.jpg` with `labels/train/a.txt`, and corresponding `validation` and `test` folders |

Use the extracted ZIP root as the notebook dataset directory. For classification, use the sorted names in `classes.txt` as a common index across partitions, since folders with no images can be absent. Detection preserves the original class ID order and label bytes. Its `data.yaml` uses relative image paths, maps `val` to `images/validation` and omits empty partitions. Check that the partitions required by your notebook are populated. ResearchForge does not contact Kaggle or start training.

### Split API

- `POST /projects/{project_id}/splits` accepts JSON with `version` (full lowercase SHA-256), `seed`, `train`, `validation` and `test`. It returns the saved ID and manifest.
- `GET /projects/{project_id}/splits` lists saved summaries newest first, omitting individual assignments.
- `GET /projects/{project_id}/splits/{split_id}/export` downloads a ZIP built from the saved assignments and source archive.

### Fixed assignments v1

Save the exact source ZIP in the project first. Under **Import fixed assignments (v1)** select the original
assignment manifest and its trusted fingerprint freeze. The equivalent multipart endpoint is
`POST /projects/{project_id}/splits/import` with fields `manifest` and `freeze` (each JSON file up to 1 MiB).
The files identify the source dataset independently of the automatic split form. Reimport returns the same ID.

Use the split manifest schema without a database ID, with a versioned algorithm such as `roadguard-scene-v1`,
complete assignments, no exclusions, and accurate summaries. Detection summaries may include negative counts.
The freeze supplies `dataset` (ZIP SHA-256), `canonical_manifest` and `partitions` with a count and sha256 for
train, validation and test. Other study panels are outside the import. Hash compact sorted-key UTF-8 JSON
with array order preserved. Each partition hashes an object containing classes and its ordered assignments,
including label_sha256 for detection. Empty partitions use a null digest.

ResearchForge checks archive contents and exact duplicate grouping. Trusted pins establish agreement with
the supplied study files. They cannot independently authenticate their origin or establish scene separation.
Select the imported split ID for experiments. Creating an automatic split recomputes membership.

## Experiment registry

Restart FastAPI to create the local `experiments` table and restart Next.js for the new routes. Once a project has a saved split, **Experiments** appears below **Dataset splits**. Register a specification with a split, objective, model name, training seed (0 through 4294967295), code version, epochs, batch size, learning rate and optimizer. Use a reproducible code reference such as a Git commit or a numbered notebook version. The training seed is independent of the split seed.

ResearchForge assigns a UUID and records the task type and original dataset ZIP SHA-256 from the selected project's saved split. The split's manifest also records the split seed, proportions and exact image assignments. The dataset hash identifies the source archive, not the exported split ZIP. The specification is fixed. Register another experiment to change it or record another run.

### Manual Kaggle Notebook workflow

The [ResearchForge notebook](../notebooks/researchforge.ipynb) runs a pretrained [YOLO11 nano](https://docs.ultralytics.com/models/yolo11/) detection baseline. Classification still requires you to implement `train_classification` as described in the notebook. The steps below are for RoadGuard.

1. Restart the updated API and web app. In the intended RoadGuard project upload a [YOLO ZIP](#yolo-object-detection) with real images and annotations. Save a split, for example 70% train, 15% validation and 15% test. Check the saved counts and warnings. Each partition needs images and at least one labeled object. Individual negative images may have empty labels. Check scene and route overlap manually before training.
2. In **Experiments** select that detection split. For a first run try model `yolo11n.pt`, training seed `42`, `10` epochs, image size `640`, batch size `8`, optimizer `AdamW`, learning rate `0.001`, objective `RoadGuard detection baseline` and the Git commit of the notebook as code version. Register the experiment. These are suggested settings, with no measured performance implied.
3. Expand that experiment. Click **Download specification** and **Download split ZIP**. Keep the two exports together. Older specifications without `training_parameters.image_size` remain readable. Register a new detection experiment to supply it. Never edit a saved specification to change settings.
4. In Windows File Explorer enable file name extensions. Rename a **copy** of the split ZIP to `split.bin` to keep the upload intact during dataset import. On [Kaggle Datasets](https://www.kaggle.com/datasets) create a private dataset, upload `split.bin` and `experiment.json` as individual files, give it a title and create it. Only upload data you have permission to share with Kaggle.
5. Create a private Python notebook on [Kaggle](https://www.kaggle.com/code). Use **File → Import Notebook** to upload `notebooks/researchforge.ipynb`. In **Add Input** select your private dataset. Copy the two mounted file paths from the Input pane into `SPEC` and `SPLIT` in the settings cell. An intact .zip path works too.
6. Under notebook **Settings** set **Accelerator** to a GPU (for example T4) and **Internet** to **On**. The notebook requires CUDA and uses GPU 0. Internet access is needed for pip to install [ultralytics 8.4.42](https://pypi.org/project/ultralytics/8.4.42/) and for the initial pretrained weights download. Use a fresh Kaggle Python session with its supplied PyTorch. No local GPU or Ultralytics installation is required.
7. Choose **Mark running** in ResearchForge when starting the job. Choose **Save Version → Save & Run All** in Kaggle. Review the logs. On failure, inspect the exception, choose **Mark failed** and register a new run after correcting the cause. For GPU memory errors try a smaller batch. Do not import partial outputs or reuse a previous session's files.
8. From the successful saved version's **Output** tab download `best.pt`, `evaluation.json` and `result.json` from `/kaggle/working`. Keep all three together. On Windows compare `Get-FileHash -Algorithm SHA256 -Path .\best.pt, .\evaluation.json` against the artifact hashes in `result.json`. In the original project expand that experiment, select **Notebook result JSON**, choose `result.json`, click **Import result**, review the metrics and hashes, then **Mark completed** separately.

#### Settings and measurement rules

Only `yolo11n.pt` is supported by this baseline. The notebook passes the registered training seed, epochs, batch size, image size (64–1280 pixels in steps of 32), optimizer (AdamW, Adam or SGD) and initial learning rate to [Ultralytics training](https://docs.ultralytics.com/modes/train/). Other training parameters are rejected. The split seed controls dataset assignment separately. GPU kernels and Kaggle environment changes may affect reproducibility.

Training sees only train and validation paths. It learns from train and selects `best.pt` using validation fitness. The notebook reloads that checkpoint to measure validation and then performs one final test evaluation. Keep test results out of tuning decisions. `evaluation.json` records both splits. The registry accepts one metric set, so **all metrics in result.json come from test**. [Ultralytics box metrics](https://docs.ultralytics.com/modes/val/) map to `map50` (mAP at IoU 0.50), `map50_95` (mAP over 0.50–0.95), `precision` and `recall` (class means). Missing targets, invalid scores or a missing checkpoint stop result generation. The notebook hashes the saved weights and evaluation report. Only reported metadata reaches ResearchForge.

The notebook compares the original dataset SHA-256, split ID and task type, checks the class list, assignments, counts and required files, and hashes every assigned image. It expects the current export format, at least one training image, up to 515 files and 40 MiB expanded including metadata. Empty YOLO labels are valid. The original archive is unavailable for rehashing and the manifest has no label digests. These checks detect inconsistent inputs but cannot authenticate the exports or establish that training occurred. Local tests use a mocked trainer to check the workflow. They provide no evidence of model quality.

See [Kaggle's notebook guide](https://www.kaggle.com/docs/notebooks) for sessions and saved versions. The [synthetic result](../examples/synthetic-result.json) illustrates the detection schema with fictional identifiers, hashes and scores.

### Result validation and API

- The result must match the specification's `experiment_id`, `dataset_sha256`, `split_id`, `task_type` and `code_version`. Use full lowercase hexadecimal SHA-256 hashes. Unknown fields are rejected.
- Classification requires `accuracy`. Detection requires `map50` and optionally accepts `map50_95`. Both accept optional `precision`, `recall` and `f1`. Every score must be a finite number between 0 and 1 inclusive.
- Include 1–32 distinct artifact filenames with SHA-256 values and nonblank environment strings for `python`, `framework` and `accelerator`. Each artifact may also declare an integer `size_bytes` from 0 through 9007199254740991. The browser accepts result files up to 64 KiB. Import saves only metadata. A separate artifact integrity check compares a local file with the imported checksum.
- `POST /projects/{project_id}/experiments` registers a specification. `GET` on the same path returns project records, history and results. Under that path use `POST /{experiment_id}/status` with `{"status":"running"}` or `POST /{experiment_id}/result` with the result JSON body. Each experiment accepts one result. Repeated imports and mismatches return 409 without overwriting the first result.

### Experiment reproducibility manifests

Restart FastAPI once to create the append-only `experiment_manifests` table. Existing experiments start with no snapshot and retain their original specifications, result format and bundles. A reproducibility manifest is a separate JSON download. The bundle's existing `manifest.json` still describes the dataset split.

1. Save a dataset and split, then register an experiment. Open **Experiments → Reproducibility**. You can capture the proposed settings before running anything.
2. Enter any known declarations and select **Create manifest**. Use a non-secret external run ID or a plain HTTP(S) URL without credentials, query or fragment. Leave unknown fields blank. Declarations are stored in plain text and included in exports. Keep tokens, signed links and environment dumps out of all fields.
3. Run the experiment manually outside ResearchForge. Update its status and import the matching result through the existing workflow. No lifecycle action automatically creates or edits a snapshot.
4. Open the latest revision, check the declarations, then select **Save new revision** to capture changed inputs. Review missing fields and use **Previous revision** or **Next revision** to inspect history. **Export manifest JSON** downloads the displayed revision. Retain the matching split export, code and external files separately.

#### Manifest API

Use the following PowerShell example with an existing project and experiment. Posting creates a permanent snapshot. Replace the example metadata with actual values or send `{}` for registry data alone.

```powershell
$project = Read-Host 'Project ID'
$experiment = Read-Host 'Experiment UUID'
$url = "http://127.0.0.1:8000/projects/$project/experiments/$experiment/manifest"
$body = @'
{
  "repository": "https://example.org/research/training",
  "architecture": "ExampleNet",
  "model_configuration": {"width": 64},
  "dependencies": {"example-package": "1.2.3"},
  "execution_reference": "example-run-id"
}
'@
$saved = Invoke-RestMethod -WebSession $session -Method Post -Uri $url -ContentType 'application/json' -Body $body
Invoke-RestMethod -WebSession $session -Uri $url
Invoke-WebRequest -WebSession $session -Uri "${url}?revision=$($saved.revision)&download=true" -OutFile "$experiment-r$($saved.revision).json"
```

- `POST /projects/{project_id}/experiments/{experiment_id}/manifest` accepts a complete set of optional declarations and returns 201. Omitted declarations become null. Each changed submission appends a revision, even for an experiment without a result.
- `GET` on that path returns the latest stored snapshot. Add `?revision=1` for an exact revision and `download=true` for an attachment. `GET /projects/{project_id}/experiments?include_manifest=true` includes the latest snapshot or null for each experiment. The default listing is unchanged.
- Missing or foreign resources return 404. Duplicate latest inputs, inconsistent references, commit conflicts and changed archive or split contents return 409. A busy SQLite writer can cause 503. Retry after the indicated delay.
- The JSON request limit is 1 MiB (413). Invalid fields, non-finite numbers and duplicate keys after trimming return 422. The server derives IDs from the project and experiment. Clients cannot supply IDs or verification flags in the body.

Project scoping checks the links between experiments, splits and datasets. There is no user authentication or per-user authorization. Anyone with API access can choose any project ID. Keep the application on a trusted local machine.

#### Schema version 1

| JSON fields | Meaning |
| --- | --- |
| `schema_version`, `revision`, `created_at` | Format version, per-experiment revision starting at 1, UTC creation time |
| `project_id`, `experiment_id`, `status`, `specification` | Local registry snapshot including task, model name, training seed, parameters, objective and code version |
| `dataset`, `split` | Dataset ID, filename and ZIP version. Split ID, algorithm, seed, proportions and ordered classes |
| `local` | Recomputed dataset, configuration and split hashes plus `partitions.train`, `partitions.validation` and `partitions.test`, each with count and SHA-256 |
| `declared` | Repository HTTP(S) URL without credentials, query or fragment, full lowercase Git commit (40 or 64 hex digits), architecture, flat model configuration (up to 64 scalar values), dependencies (up to 256 package-to-version strings), hardware and execution reference |
| `reported_result` | Imported Python, framework and accelerator strings under `environment`, reported artifact names and SHA-256 values, local import time and `artifact_bytes_verified: false`. New post-import snapshots also capture reported `metrics`. Earlier revisions remain unchanged. |
| `completeness` | `missing` lists absent declarations, environment fields, artifacts, empty partitions and missing detection image size. `metadata_complete` only means that checklist has no gaps |

For example, before result import, the `reported_result` section is

```json
{
  "environment": {"python": null, "framework": null, "accelerator": null},
  "artifacts": null,
  "artifact_bytes_verified": false,
  "imported_at": null
}
```

A registered 40- or 64-digit hexadecimal code version counts as a declared commit. Short hex versions of at least seven digits must match the supplied commit prefix. ResearchForge never resolves a short hash or contacts a repository. Use a versioned name for a non-Git code reference.

#### Fingerprints and integrity

Creation checks experiment and result identities, hashes the exact stored ZIP bytes and reruns local inspection and split generation against the saved settings. The reconstructed split must match the stored one. Repacking a ZIP can change its version. Revisions remain readable without rerunning these checks.

Structured hashes use SHA-256 over Python `json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")`. Object key order and whitespace in input JSON are immaterial. Array order, case, Unicode code points and numeric representations after validation matter.

- `local.configuration_sha256` hashes one object containing `model_name`, `task_type`, `seed`, `training_parameters`, `code_version` from the specification, `architecture`, `model_configuration`, `repository`, `commit`, `dependencies` from declarations, and `split` containing dataset `version`, split `seed`, `train`, `validation`, `test`. Timestamps, execution references and experiment IDs are excluded.
- `local.split_sha256` hashes the saved split object before the export adds `split_id`. The pretty-printed exported file has its own byte hash.
- Each nonempty partition hashes an object with ordered `classes` and that partition's ordered `assignments`. Assignments include paths and SHA-256 of the original image bytes. Detection adds `label_sha256` for the exact label bytes, including empty labels. Empty partitions have count zero and a null digest.

These checks establish local consistency at creation time. A hash of declared settings cannot establish that a notebook used them. Snapshot creation does not check external artifacts, metrics, dependency installations or hardware. Even complete metadata cannot guarantee identical training or prove reproduction. Snapshots are immutable through the API, without protection against direct SQLite edits. Creation is synchronous and depends on the installed inspector and split algorithm.

### Artifact integrity

Restart FastAPI to create the local `artifact_verifications` table and restart Next.js. Open **Experiments → Reproducibility**. After importing a result, save a manifest revision containing its artifact declarations. A pre-import revision has no files to check. Under **Artifact integrity**, choose a local file beside the intended declaration and select **Check checksum**. The file may have a different local name.

Open a history entry to compare SHA-256 values and download **Export evidence JSON**. **Export history JSON** includes all attempts and the latest state for each declaration in the selected revision. Use **Previous revision** and **Next revision** to inspect earlier checks. Creating a new revision starts a separate history, even if the declarations are identical. The original result and snapshot (including its historical `artifact_bytes_verified: false`) remain unchanged.

| State | Meaning |
| --- | --- |
| `unverified` | The revision has a declared digest and no recorded attempt for this artifact. |
| `matched` | SHA-256 of a complete, nonempty submission equals the declaration. |
| `mismatch` | A complete, nonempty submission has a different digest. |
| `unavailable` | An empty, interrupted, timed-out or incomplete transfer prevented comparison. No partial checksum is recorded. |
| `missing_checksum` | A historical declaration lacks a digest. A complete file can be hashed, but no comparison is possible. New result imports still require SHA-256. |

The latest recorded attempt determines each summary. History is newest first and preserves mismatches after a later match. A size discrepancy is separate from the digest comparison. A match establishes byte-level agreement with the declared checksum only. It cannot establish authenticity, safety, training correctness, metric accuracy or successful reproduction. There is no experiment-wide verification flag.

#### Verification API

Use `/projects/{project_id}/experiments/{experiment_id}/verifications` with a required positive `revision`. The zero-based `artifact_index` selects an entry in the revision's ordered `reported_result.artifacts` array.

| Request | Purpose |
| --- | --- |
| `GET ?revision=2` | Retrieve `summary` and `history` for revision 2. |
| `POST ?revision=2&artifact_index=0` | Send one raw file as `application/octet-stream`. A completed check returns 201, including a confirmed mismatch. |
| `GET ?revision=2&verification_id=5` | Retrieve one scoped evidence record. |
| Append `&download=true` to either GET | Export the selected evidence or complete revision history as JSON. |

For example, in PowerShell inspect the summary first and select the correct revision and index. The POST creates permanent local evidence.

```powershell
$project = Read-Host 'Project ID'
$experiment = Read-Host 'Experiment UUID'
$revision = Read-Host 'Manifest revision'
$url = "http://127.0.0.1:8000/projects/$project/experiments/$experiment/verifications?revision=$revision"
(Invoke-RestMethod -WebSession $session -Uri $url).summary
$index = Read-Host 'Artifact index'
$file = Read-Host 'Local file'
$check = Invoke-RestMethod -WebSession $session -Method Post -Uri "$url&artifact_index=$index" -InFile $file -ContentType 'application/octet-stream'
$check
Invoke-WebRequest -WebSession $session -Uri "$url&verification_id=$($check.verification_id)&download=true" -OutFile "evidence-$($check.verification_id).json"
```

#### Evidence schema and limits

Schema version 1 stores `verification_id`, `project_id`, `experiment_id`, `manifest_revision`, the canonical full snapshot `manifest_sha256`, `artifact_index`, declared `name`, `declared_sha256`, `computed_sha256`, `declared_size_bytes`, `observed_size_bytes`, `outcome`, UTC `verified_at`, `method` (`sha256-stream-v1`) and a nullable `failure` message. Unknown declared sizes are null. A failure's observed size counts bytes received before processing stopped. The database uses an integer primary key and a composite foreign key to the project, experiment and revision.

- Maximum **8 MiB** per file, **60 seconds** for the incoming stream and **four concurrent checks per API process**. Provide `Content-Length` or `X-Artifact-Size` for the actual transfer. If both are present they must agree. The declared artifact size is independent of this transport check.
- FastAPI streams opaque bytes into SHA-256 in blocks of at most 64 KiB. It never opens a client path, downloads a URL, runs model code, deserializes a file or creates a temporary artifact file. The browser sends the selected bytes to the local server without a filename. Transport chunks can exceed 64 KiB. Next.js and other intermediaries may buffer data or time out earlier than FastAPI.
- SQLite holds no write transaction during hashing. A short transaction rechecks project membership, revision fingerprint and declaration before appending evidence. Invalid references (404), changed or malformed declarations (409), oversized files (413), invalid media types (415), missing lengths (411), conflicting headers (400), exhausted capacity (429) and database contention (503) do not create a comparison.
- Empty bodies (422), short or interrupted transfers (400) and timeouts (408) can return an `unavailable` evidence record. The browser rejects empty and oversized files before upload. After a connection failure, refresh history before retrying. A request that never reaches the API cannot produce evidence.
- Use a trusted local instance. Project scoping does not authenticate a caller. SQLite and exported JSON are unsigned and can be modified outside the application. Retain original files and independently trusted declarations separately. Attempts accumulate without a retention limit. Each history request loads the entire revision, so disk use and response memory grow with the number of attempts.

Both historical RoadGuard pilot result formats support checks of `best.pt` and `evaluation.json` without editing the result or supplying declared sizes. Checks require an explicit manifest revision and manual file selection. No Kaggle access is involved.

### Portable experiment evidence (schema 1)

Open a project's experiment, select a saved reproducibility revision and choose **Download evidence bundle**. Any saved revision is eligible, even before result import. The existing completed experiment ZIP at `/bundle` remains separate.

The local API accepts `GET /projects/{project_id}/experiments/{experiment_id}/evidence-bundle?revision=N`. A positive revision is required. For example, in PowerShell from the repository root with the API running:

```powershell
$project = Read-Host 'Project ID'
$experiment = Read-Host 'Experiment UUID'
$revision = Read-Host 'Saved revision number'
$zip = "experiment-evidence-$experiment-r$revision.zip"
Invoke-WebRequest -WebSession $session -Uri "http://127.0.0.1:8000/projects/$project/experiments/$experiment/evidence-bundle?revision=$revision" -OutFile $zip
.\.venv\Scripts\python.exe -I -S apps\api\validate_evidence.py $zip
.\.venv\Scripts\python.exe -I -S apps\api\validate_evidence.py $zip --json
```

Recipients can take a trusted copy of `apps/api/validate_evidence.py` and run `python -I -S validate_evidence.py FILE.zip` offline with Python 3.11+ and its standard library. No database, package installation, extraction or model loading is involved. Exit 0 indicates internal consistency, 1 invalid content, 2 unreadable input or incorrect usage.

| Entry | Contents |
| --- | --- |
| `bundle.json` | Schema version, project, experiment, revision, canonical manifest SHA-256, UTC export time, snapshot method, attempt count, highest visible verification ID (null when empty), result state and missing fields |
| `manifest.json` | Immutable snapshot including original specification, seeds, dataset and split fingerprints, configuration, partition hashes, declarations and captured report |
| `reported-result.json` | Revision identity, state, metrics, execution environment, artifact declarations and import time from that snapshot alone |
| `artifact-verifications.json` | Per-declaration summary and complete revision history in descending verification ID order, including earlier mismatches |
| `README.txt` | Evidence interpretation and limitations |
| `checksums.json` | Each other filename mapped to its exact byte count (`size_bytes`) and lower-case SHA-256 (`sha256`). The index excludes itself and ZIP container metadata. |

JSON uses sorted keys, compact UTF-8 encoding and finite numbers. The validator checks the index, identities, configuration fingerprint, declaration associations, outcomes and summaries. A result state of `captured` includes reported metrics. Both `not_imported` and `metrics_not_captured` use null metrics. The latter preserves a historical import whose snapshot omitted scores. Export never consults the current result to fill gaps.

Export uses one read-only SQLite transaction. The first snapshot read fixes visibility. The timestamp describes export time and the highest ID describes this revision only. Later attempts can appear in another export of the same immutable revision. Its original `artifact_bytes_verified` flag never changes. An unverified declaration has no attempt, an unavailable attempt has no completed digest, and a missing checksum prevents comparison. A mismatch requires two different digests.

**Limits and sharing.** Exactly six fixed, uncompressed regular entries, up to 1 MiB each, 2 MiB total payload, 2 MiB plus 4096 bytes for the archive, 32 artifact declarations and 500 verification attempts. Excess history or size fails with HTTP 413 without truncation. Inconsistent evidence or detected sensitive metadata fails with 409 without rewriting the fingerprint. Missing or out-of-project revisions return 404. Project scoping provides no authentication.

Keep the original ZIP intact. The v1 validator requires matching local and central headers, contiguous entries and a single ZIP directory without comments or extra fields. Repacking can fail these checks. Import must precede or coincide with snapshot creation, and verification times must fall between creation and export inclusive. A machine clock adjustment can cause a chronology check to fail.

The exporter reads stored metadata only. It never adds datasets, models, database files or machine environment variables. It blocks recognizable absolute paths, common credential patterns and URLs with credentials, queries or fragments. These checks can miss private free text or reject harmless strings. Review objectives, filenames, settings and other declarations before saving or sharing. Correct sensitive declarations in a new revision where possible.

Checksums are unsigned. Anyone able to replace the payloads and index can rewrite both. Offline validation cannot check the source files, establish authenticity, prove that training occurred, confirm reported metrics or demonstrate reproducibility. Keep independently trusted originals for later comparisons.

### Download an experiment bundle

After importing a result and marking the experiment **completed**, expand its entry on the project page and select **Download Experiment Bundle**. The two actions remain independent. For an existing completed record without a result, import the result first.

The ZIP contains five files with fixed names. The download name uses the experiment UUID.

| File | Contents |
| --- | --- |
| `experiment.json` | Registered specification including model, training parameters, training seed and code version |
| `manifest.json` | Same manifest as the split ZIP, including original dataset SHA-256, split ID, split seed, proportions, image hashes and assignments |
| `result.json` | Imported metrics, environment and artifact names and hashes |
| `history.json` | Experiment ID, current status, UTC creation and import timestamps and manual status changes |
| `README.md` | Instructions for reproducing the experiment externally |

The registry checks project ownership and consistency of the stored identifiers. The metrics, environment and artifact hashes are **reported metadata**. ResearchForge does not independently verify the external run or fetch its files. Keep the split ZIP, source code, environment details and model artifacts separately. The bundle alone cannot recreate an execution environment or guarantee identical results.

Under `/projects/{project_id}/experiments/{experiment_id}`, use `GET /specification` for the standalone specification and `GET /bundle` for the completed experiment ZIP. A missing or out-of-project experiment returns 404. An incomplete experiment, absent result or inconsistent provenance returns 409.

Run `.\.venv\Scripts\python.exe -m pytest apps/api/test_experiments.py -q` from the repository root to exercise the workflow. The tests create local synthetic images and fictional result metadata, export and compare the files, and restart the app against a temporary SQLite database. They do not run training or contact Kaggle.

## Research documents

Open a saved project, choose one PDF and click **Upload PDF**. Each upload accepts up to **8 MiB (8,388,608 bytes)** to keep local processing manageable. Repeat to add another paper. Reloading the page lists the project's documents newest first.

- `POST /projects/{project_id}/documents` accepts one multipart field named `file`. Use a nonempty, unencrypted PDF with a `.pdf` extension. The API checks the file size, header and readability before saving.
- `GET /projects/{project_id}/documents` returns each document's ID, project ID, filename, page count and status. The browser uses the same paths with an `/api` prefix through Next.js.

FastAPI uses `pypdf` to extract embedded text during the request. The status is `ready` when at least one page has text or `no_text` when none does. Scans can be saved, but there is no OCR. Blank pages keep their page numbers. Complex layouts may produce text in a different reading order.

On startup, FastAPI creates the `documents` and `document_pages` tables if missing. Each upload stores the original PDF bytes and metadata in `documents` and one text row per page, numbered from 1, in `document_pages`. Both writes commit together in the local SQLite database. Rejected uploads leave no document. The size limit applies to the uploaded file, not its decompressed contents. Use trusted local PDFs.

## Search research

Open a project and enter keywords in **Search research**. For example, `road damage` finds pages containing either word. Only extracted page text is searched. Image-only scans need OCR before upload. Existing PDFs are searchable without re-uploading or migrating the database.

`GET /projects/{project_id}/research/search?q=road%20damage` returns up to 20 matching pages. Each result includes `document_id`, `filename`, `page_number`, an `excerpt` of up to 300 characters and a `source_label` such as `trial.pdf, p. 3`. Page numbers start at 1 and follow PDF order, so printed page numbers may differ. No matches returns `[]`. A missing project returns 404. Queries are required, may contain up to 200 characters and must include a letter or number (422 otherwise).

Each search builds a temporary SQLite FTS5 index from that project's nonempty pages. BM25 favors pages where query terms occur frequently relative to page length and gives more weight to rarer terms. Ties sort by document ID and then page number, both ascending. Punctuation separates words and search operators are treated as ordinary words. There is no phrase or semantic search.

On SQLite builds without FTS5, the API scans the same pages and ranks by the total number of case-insensitive whole-word matches. Accent handling and ranking can differ. Both approaches read the project's text on every search and are intended for small local collections.

## Ask your PDFs

Use Python 3.11 or newer. Install the dependencies below, then configure a chat-completions-compatible provider in the same PowerShell session that launches FastAPI. For example, if a local model server is listening on port 1234, replace the model placeholder with its installed model ID.

```powershell
Set-Location E:\ResearchForge
$env:RESEARCH_LLM_URL = "http://127.0.0.1:1234/v1/chat/completions"
$env:RESEARCH_LLM_MODEL = "your-local-model-id"
Remove-Item Env:RESEARCH_LLM_KEY -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -m uvicorn apps.api.main:app --host 127.0.0.1 --port 8000 --reload
```

The URL is the full POST endpoint. For a provider requiring Bearer authentication, set `RESEARCH_LLM_KEY` in the API process environment instead of clearing it. Keep keys out of the frontend and source control. No provider is selected by default. A remote endpoint receives the question and up to three 3,000-character windows of extracted PDF text. Choose a trusted endpoint appropriate for your documents. Search and upload work without an LLM.

Start Next.js as described below, open a project, upload a text PDF and enter a question under **Ask your PDFs**. The API accepts up to 200 characters. Each question opens an in-process MCP SDK session bound to the API database, calls `search_project_pages` and reads up to three matches with `get_document_page`. No separate MCP process needs to be started.

The API sends system instructions separately from the JSON containing the question and untrusted page text. The model has no tools and cannot choose the project, run commands, change the provider or request additional pages. It must return JSON in `choices[0].message.content` such as `{"citations":[{"source":1,"quote":"Latency is 42 ms."}]}`, or `{"citations":[]}` for insufficient evidence.

Answers consist of up to three direct quotations of at most 600 characters each. The API checks every source number and exact quote against the supplied passages after whitespace normalization. It creates numbered references using the retrieved filenames and PDF page numbers. Missing evidence or an unverified reference yields no answer. Keyword retrieval can miss context. A genuine quote can still be irrelevant, misleading or influenced by malicious PDF text. Review the surrounding original pages before relying on it.

FastAPI creates `research_answers` on startup. `POST /projects/{project_id}/research/answers` accepts `{"question":"What latency was measured?"}` and returns the saved record. `GET` on the same path returns that project's history newest first. The question, answer, citation references and status (`answered`, `insufficient_evidence`, `retrieval_error` or `provider_error`) persist in local SQLite. If the provider is missing, unreachable or returns malformed output, the saved message explains the failure. Submit the question again after correcting the configuration.

Run `.\.venv\Scripts\python.exe -m pytest apps\api apps\research_mcp` to test the workflow using temporary databases, synthetic PDFs and fake provider responses. No model, paid service or API key is required.

## Create a research plan

Use the same FastAPI environment variables as **Ask your PDFs** and restart the API after updating the code. On the project detail page choose **Create research plan**. Each click requests a new proposal based on the current goal, device and limits. The newest saved request opens first. Expand older entries to see their traces.

1. **Research** searches the project's PDFs using the first 200 characters of words from the goal. The existing local MCP client reads up to three matching pages. The model receives up to 3,000 characters per page plus the project settings. Only use a provider allowed to see that material.
2. **Planner** proposes a baseline, a candidate, a metric, a validation strategy and the device and limits for evaluation. The only allowed document claims are short direct quotations linked to numbered sources. The provider receives untrusted PDF text as data and has no tools.
3. **Critic** checks the two model names differ, the device and numeric limits match the project exactly, and every quotation appears in its cited passage. Unset limits must remain unset. The application supplies filenames and page numbers from MCP.
4. If the Critic finds problems, the Planner gets the draft, feedback and same evidence for **one revision**. Another failed check ends the run with `needs_review`. The UI withholds unverified claims. No model training, file uploads, cloud operations or changes to project data occur.

The provider must return a JSON object containing `plan` in the chat response. For example, if source 1 contains the quoted sentence and the device and limits match the project, a valid response could be

```json
{
  "plan": {
    "baseline": "MobileNet",
    "candidate": "EfficientNet",
    "metric": "F1",
    "validation": "grouped",
    "target_device": "Pixel 8",
    "max_latency_ms": 40,
    "max_model_size_mb": 12.5,
    "claims": [{"source": 1, "quote": "Road damage detection used MobileNet."}]
  }
}
```

The provider can return `{"plan":null}` for insufficient support. Missing configuration, no matching text, retrieval failures and provider errors produce saved statuses. Configure the provider or supply relevant documents and request another plan to retry. Malformed responses stop the run. The Critic verifies quotations and constraints but cannot establish scientific validity, relevance, model availability or actual device performance.

`POST /projects/{project_id}/research/plans` takes no body and returns the completed request. `GET` on the same path returns that project's history. The only workflow write is a row in `research_plans` containing the request snapshot, latest draft if available, evidence references, final critique, status and step trace. FastAPI creates the table on startup. Runs are synchronous and saved at completion, so an interrupted process cannot resume an unfinished run.

## SQLite migration

Start FastAPI from the repository root to use the existing `researchforge.db`. On startup, `migrate_projects()` in `apps/api/main.py` creates the projects table if needed, checks `PRAGMA table_info(projects)`, and adds only missing constraint columns with `ALTER TABLE` in one transaction. No manual migration command is needed.

Existing projects keep their IDs, names and goals. Their target device defaults to **Unspecified** and both limits default to SQL `NULL`. Later startups leave saved values intact.

`compose.yaml` describes a future PostgreSQL setup and is reserved for a later milestone; it is not used by the current SQLite setup.

## Windows PowerShell commands

Run these commands from the repository root (`E:\ResearchForge`).

### 1. Install dependencies

Create the Python virtual environment and install API/test packages with `uv`:

```powershell
uv venv
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
```

(If you prefer standard `venv` + `pip` instead of `uv`: `python -m venv .venv` followed by `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`.)

Install the Next.js frontend dependencies with `pnpm`:

```powershell
pnpm --dir apps\web install
```

### 2. Start the FastAPI server

Start the backend from the repository root so `apps.api.main` imports cleanly and `researchforge.db` is created in `E:\ResearchForge`. It listens on `http://127.0.0.1:8000`, which `apps\web\next.config.mjs` proxies `/api/projects` to:

```powershell
.\.venv\Scripts\python.exe -m uvicorn apps.api.main:app --host 127.0.0.1 --port 8000 --reload
```

### 3. Start the Next.js server

In a separate PowerShell terminal at `E:\ResearchForge`, start the frontend on `http://127.0.0.1:3000`:

```powershell
pnpm --dir apps\web dev
```

### 4. Run the API tests

Run `pytest` as a module from the repository root so `apps.api.main` is on Python's module search path:

```powershell
.\.venv\Scripts\python.exe -m pytest
```

To verify the Next.js production build:

```powershell
pnpm --dir apps\web build
```

### 5. Evaluate retrieval

From `E:\ResearchForge` in PowerShell, run the following after installing the Python dependencies. Neither server needs to be running.

```powershell
.\.venv\Scripts\python.exe -m apps.api.evaluate
```

The command creates a fresh temporary folder and selects `evaluation.sqlite3` before FastAPI starts. It generates two synthetic three-page PDFs in memory, uploads them through the in-process API, then queries the same search endpoint as the project page. It removes the temporary database on exit and never opens `researchforge.db`. The fixture text and labels live in `apps/api/evaluate.py`.

| Query | Expected evidence | Purpose |
| --- | --- | --- |
| `throughput` | notes.pdf, p. 3 | Single matching page |
| `battery` | results.pdf, p. 2 | Measurements vs. a test schedule |
| `latency budget` | results.pdf, p. 1 | Approved limit vs. a template repeating both terms |
| `volcano` | No results | Check for false positives |

Each answerable query has exactly one relevant page. Its rank is the first 1-based position matching both the unique fixture filename and PDF page number. A missing page contributes zero to both metrics.

- **Recall@5** is the number of answerable queries whose labeled page appears at ranks 1 through 5 divided by all answerable queries.
- **Mean reciprocal rank (MRR)** averages `1 / rank` over all answerable queries, including zeros for misses. It uses the full returned list, currently capped at 20 pages. A hit at rank 6 contributes 1/6 to MRR and zero to Recall@5.
- **No-match checks** pass only for an empty result list. They have no relevant page and are excluded from both averages.

The harness prints per-query outcomes and rounds aggregate scores to four decimal places. This small regression check exercises extraction and ranking. It does not measure performance on real research collections.

### 6. Run the local Research MCP server

Use the official Python MCP SDK installed by `requirements.txt`. Start FastAPI at least once to initialize the database and use the web app to upload a PDF. The MCP server can then run independently. From Windows PowerShell, start it with

```powershell
Set-Location E:\ResearchForge
.\.venv\Scripts\python.exe -m apps.research_mcp.server
```

The process waits for MCP messages on standard input and writes protocol responses to standard output. It uses DATABASE_URL or POSTGRES_URL if set, otherwise `researchforge.db` in the working directory, in read-only mode. It does not start a network listener. Use Ctrl+C to stop a manually started process.

| Tool | Arguments | Structured result |
| --- | --- | --- |
| `search_project_pages` | Positive integer `project_id`, `query` of 1–200 characters containing a word or number, integer `limit` of 1–20 (default 5) | `results` in API ranking order, each with `document_id`, `filename`, `page_number`, `source_label` and `excerpt`. No matches gives an empty list. |
| `get_document_page` | Positive integers `project_id`, `document_id`, `page_number` (starting at 1) | The same citation fields plus full extracted `text` in place of the excerpt. Blank pages may return empty text. |

Missing projects, invalid arguments and unavailable pages produce MCP tool errors. A document from another project produces the same error as a missing page. Project IDs scope queries. Anyone who can run the local server can supply any project ID, so use it only with trusted local clients. There are no upload, deletion, training or network tools.

#### PowerShell client example

This example launches its own stdio server, searches and reads the first matching page. Run it from the repository root. Change `project_id` to the number in your project's URL and choose a keyword from its PDFs.

```powershell
@'
import asyncio
import sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def run():
    project_id = 1
    params = StdioServerParameters(command=sys.executable, args=["-m", "apps.research_mcp.server"])
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        search = await client.call_tool("search_project_pages", {
            "project_id": project_id, "query": "battery", "limit": 3
        })
        if search.isError:
            print(search.content[0].text)
            return
        hits = search.structuredContent["results"]
        if not hits:
            print("No matches")
            return
        hit = hits[0]
        print(hit["source_label"], hit["excerpt"])
        page = await client.call_tool("get_document_page", {
            "project_id": project_id, "document_id": hit["document_id"],
            "page_number": hit["page_number"]
        })
        print(page.content[0].text if page.isError else page.structuredContent["text"])

asyncio.run(run())
'@ | .\.venv\Scripts\python.exe -X utf8 -
```

Run the stdio integration test against a temporary database with synthetic PDFs using

```powershell
.\.venv\Scripts\python.exe -m pytest apps\research_mcp -q
```

### 7. Run the local Dataset MCP server

Install the project requirements and start FastAPI once to initialize SQLite. Save datasets on the project page, then run the Dataset MCP server independently in Windows PowerShell.

```powershell
Set-Location E:\ResearchForge
.\.venv\Scripts\python.exe -m apps.dataset_mcp.server
```

The official Python MCP SDK listens on standard input and writes responses to standard output. A manually launched server waits for a client. Use Ctrl+C to stop it. The server opens the working directory's `researchforge.db` in read-only mode and selects saved metadata and summaries only. It exposes no archive contents, file operations, uploads, deletion, splitting, training or network tools.

| Tool | Structured result |
| --- | --- |
| `list_project_datasets(project_id)` | A `datasets` list, newest first. Each record contains `version`, `dataset_type`, `filename` and `summary`. |
| `get_dataset_report(project_id, version)` | One matching record in the same format. |
| `compare_dataset_versions(project_id, first_version, second_version)` | Both versions' identifiers, filenames and types, plus `counts`, `class_distribution` and `not_comparable`. |

Use a positive integer project ID and the full 64-digit hexadecimal SHA-256 versions from the listing. The short version displayed in the UI is insufficient. An unknown project produces a tool error. A version from another project produces the same error as an absent version. Local clients can choose any project ID, so use trusted clients only.

Each numeric comparison reports `first`, `second` and `delta` (second minus first). Total images include corrupt files. Duplicate copies are already included in valid totals. Within a type, classes match by exact name. Absent classes contribute zero and are marked added or removed. Classification compares valid and corrupt images per folder. Detection compares boxes per class and shows both class IDs to reveal changes in label order.

Across types, only total, valid, corrupt and duplicate image counts are compared. Classification folders and declared detection classes have different meanings. The server returns a null class distribution and lists the excluded fields with reasons in `not_comparable`. Summaries cannot identify which images changed, detect overlap between versions or assess annotation quality.

#### Dataset client example

Run this in PowerShell from the repository root. The client starts its own server. Change `project_id` to the project number from the URL.

```powershell
@'
import asyncio
import sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def run():
    project_id = 1
    params = StdioServerParameters(command=sys.executable, args=["-m", "apps.dataset_mcp.server"])
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        async def call(name, **args):
            reply = await client.call_tool(name, {"project_id": project_id, **args})
            if reply.isError:
                raise ValueError(reply.content[0].text)
            return reply.structuredContent

        datasets = (await call("list_project_datasets"))["datasets"]
        print(len(datasets), "saved versions")
        if datasets:
            print(await call("get_dataset_report", version=datasets[0]["version"]))
        if len(datasets) >= 2:
            print(await call("compare_dataset_versions",
                             first_version=datasets[1]["version"], second_version=datasets[0]["version"]))

asyncio.run(run())
'@ | .\.venv\Scripts\python.exe -X utf8 -
```

Run the integration test with `.\.venv\Scripts\python.exe -m pytest apps\dataset_mcp -q`. It uses a temporary database and checks that the database bytes are unchanged after the stdio session.
