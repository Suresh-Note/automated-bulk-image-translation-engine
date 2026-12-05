# 🌐 Automated Bulk Image Translation Engine

Translate the text in a folder of images, review each result alongside the original, and download the approved translations as PNGs.

![Python 3.13](https://img.shields.io/badge/Python-3.13-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Next.js 16](https://img.shields.io/badge/Next.js-16-000000?style=for-the-badge&logo=nextdotjs&logoColor=white)
![FastAPI backend](https://img.shields.io/badge/FastAPI-Backend-009688?style=for-the-badge&logo=fastapi&logoColor=white)
[![n8n workflow](https://img.shields.io/badge/n8n-Workflow-EA4B71?style=for-the-badge&logo=n8n&logoColor=white)](#run-from-n8n)
![Playwright 1.65](https://img.shields.io/badge/Playwright-1.65-2E7D32?style=for-the-badge)
![SQLite storage](https://img.shields.io/badge/SQLite-Storage-003B57?style=for-the-badge&logo=sqlite&logoColor=white)
[![Application and browser tests](https://img.shields.io/github/actions/workflow/status/Suresh-Note/automated-bulk-image-translation-engine/ci.yml?branch=main&style=for-the-badge&label=Tests&logo=githubactions&logoColor=white)](https://github.com/Suresh-Note/automated-bulk-image-translation-engine/actions/workflows/ci.yml)

The workspace accepts JPG, JPEG, PNG, and WebP images. FastAPI queues the batch, Playwright sends each image to Google Translate, and SQLite saves progress so you can return to the batch later.

[Start on Windows](#start-on-windows) · [Move a workspace to another PC](#move-a-workspace-to-another-pc) · [Run a batch](#run-a-batch) · [Deploy to the cloud](#deploy-to-the-cloud) · [Run tests](#test)

## Start on Windows

Install Python 3.13 with the Windows Python launcher and Node.js 24 with npm. If you already have a copy of the project, open PowerShell in the folder containing `translate_images.cmd`. To start from GitHub on a new PC, run these commands first.

```powershell
git clone https://github.com/Suresh-Note/automated-bulk-image-translation-engine.git
cd automated-bulk-image-translation-engine
```

Run the block below from the project folder. It keeps your existing `.env` and creates one with local single-user settings on a fresh checkout.

```powershell
if (-not (Test-Path -LiteralPath .env)) {
    Set-Content -LiteralPath .env -Encoding ascii -Value @(
        'AUTH_MODE=local'
        'TRANSLATION_HEADLESS=true'
        'TRANSLATION_DEBUG=false'
    )
}
.\translate_images.cmd
```

Double-clicking `translate_images.cmd` does the same thing. The launcher installs missing dependencies, starts or reuses FastAPI and Next.js, and opens [Image Translate](http://127.0.0.1:3000). The first launch needs internet access to download dependencies and the configured Playwright browser. Check `.local/` for startup logs. For a visible server console or to restart services after changing `.env`, run each command in its own PowerShell window and stop it with Ctrl+C.

```powershell
.\translate_images.cmd backend
```

```powershell
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run dev
```

If a virtual environment copied from another computer fails to start, close the services, rename `.venv`, and run the launcher again. It creates a fresh environment in this folder. If a background instance is already listening, stop the old process before restarting it. The backend exposes [health status](http://127.0.0.1:8000/health) and [interactive API docs](http://127.0.0.1:8000/docs).

### Move a workspace to another PC

**Windows backup and restore.** Stop the FastAPI backend, double-click `workspace_backup.cmd`, and select **Create backup**. Choose a new ZIP filename outside the workspace data folders. On the other PC, install the project, launch it once to install its dependencies, then stop the backend. Open the same backup tool, select **Restore backup**, and choose the archive and a destination. It creates a new workspace folder and offers to use it on the next launch. Copy your private sign-in settings separately and use the same Supabase project to access signed-in history.

On Linux, run `python -m backend.backup create workspace.zip` in the project environment. Restore with `python -m backend.backup restore workspace.zip restored-workspace` and set `DATA_DIR` to the printed path. The destination must be a new folder. Backups contain private images, account metadata, and reviews. Store them privately.

For a manual move, copy these files together.

1. Stop the backend before copying a workspace. A GitHub clone gives you the application code. Recover the following private files from your project copy or backup.

   | Copy from the old PC | What it restores |
   | --- | --- |
   | Project-root `.env` | Your settings and credentials |
   | `data/` | Local input images and approved outputs |
   | `.local/translation-state/data/` | SQLite history, private inputs, review candidates, and reports |

2. Restore these paths on the new PC before starting the launcher. If you customized `DATA_DIR`, copy that directory and its sibling `.local/translation-state/<data folder name>/`. Update `DATA_DIR` in `.env` to point to the restored data directory. For signed-in history, use the same Supabase project and account.
3. Run `.\translate_images.cmd`, open **History**, and check an existing batch and one of its images. On a fresh workspace, submit a single image to check the full workflow.

## Run a batch

### Run in the browser

1. Open the workspace. Sign in if your `.env` uses Supabase.
2. Add images or a folder using the picker, drag and drop, or paste from the clipboard. Select the source language or use automatic detection, then choose the target language.
3. Submit the batch. FastAPI snapshots the originals, queues the images and processes one at a time. The worker uploads each image to Google Translate, downloads the candidate, and checks that the image matches the translated preview.
4. Compare each candidate with the original and check the language and layout. Choose **Approve** or **Reject**. If a batch pauses, read the reason before resuming it.
5. Choose **Download approved PNGs** for a ZIP of reviewed results. **Download all PNGs** also includes candidates awaiting review. You can save an individual PNG or a **CSV report** and use **History** to reopen the batch.

The default batch limit is 100 images with up to 128 MiB of image data per upload.

To find an older translation, open **History**, enter part of an image filename, and select **Search**. Results show the first matching filename in each of your batches, newest first. **Load older batches** continues the same search.

**Review inbox** lists images awaiting your decision across all your batches. Select a filename to compare the original and translation. Before choosing **Reject**, you can enter a reason of up to 500 characters. The batch CSV includes it in the `review_note` column.

**Monthly usage** shows submissions for the current UTC month, their current outcomes, and progress toward 3,000 submissions. Translated includes images awaiting review and approved results, including approved reuses. The target is independent of your account quota.

**Language presets** saves the selected source and target in your workspace. Click a saved pair to apply it or **Remove** to delete it. Presets are stored in SQLite and travel with a workspace backup.

**Resume a folder upload.** Set the source and target languages, choose **Resume folder**, and select the folder. The app compares image contents with your workspace history, lists earlier submissions, and selects missing images that fit the current quota and batch limits. Expired, failed, cancelled, or removed images can be submitted again. Click **Translate Images** to submit the selection in groups of ten. Each accepted group appears in History. After an interruption, select the folder again to continue. Use **Choose folder** for a single ordinary batch.

**Estimate and review.** During processing, the workspace estimates remaining time from recent image completions in the same batch. A pause shows its reason. In a review dialog, choose **Compare original** to see both images. Zoom and scroll either pane to inspect the same area. Press **A** to approve, **R** to reject, or the left and right arrow keys to navigate. A saved decision advances to the next image awaiting review.

### Enable sign-in

Add these settings to the project's existing `.env`. Use an HTTPS Supabase project URL and its publishable key.

```dotenv
AUTH_MODE=supabase
SUPABASE_URL=https://YOUR_PROJECT.supabase.co
SUPABASE_PUBLISHABLE_KEY=sb_publishable_YOUR_KEY
APP_ORIGIN=http://127.0.0.1:3000
```

In **Supabase Auth → URL Configuration**, set the Site URL to `APP_ORIGIN` and add its exact callback URL, `http://127.0.0.1:3000/api/auth/callback` for this laptop. Use an asymmetric JWT signing key (ECC P-256 or RSA). Enable email confirmation and keep the PKCE links that use `{{ .ConfirmationURL }}` in the email templates. Open confirmation and password reset emails in the browser that made the request. Restart the backend after changing `.env` and double-click `translate_images.cmd`.

Optional settings in the same file

| Setting | What it enables |
| --- | --- |
| `AUTH_GOOGLE_ENABLED=true` | Google sign-in after enabling Google in Supabase and configuring its OAuth client |
| `AUTH_REQUIRE_MFA=true` | An authenticator app code before every signed-in session can access the workspace |

Supabase handles accounts, rate limits, and verification emails. For shared deployments, set `APP_ORIGIN` to the HTTPS frontend origin and allow its callback in Supabase. Configure custom SMTP to deliver confirmation and reset emails to users outside your Supabase project team. The backend host stores the images and reports, and SQLite records the owner of each batch. [Supabase SMTP setup](https://supabase.com/docs/guides/auth/auth-smtp)

Secure mode is the default. Existing batches remain in the legacy local workspace. `AUTH_MODE=local` is available for single-user use on loopback and for the existing terminal batch command. In secure mode, direct API callers such as n8n must supply an `Authorization: Bearer <access token>` header with a valid user token.

### Set up Admin and Member access

In **Supabase → Authentication → Users**, create the first administrator account or copy its user ID. Set `AUTH_ADMIN_USER_ID` to that UUID in `.env`. Set `SUPABASE_SECRET_KEY` to the project's server-side `sb_secret_` key in the same file. Restart the backend, sign in with the administrator account, and open **Admin Dashboard**. Add existing Supabase accounts by ID and email, or create email/password accounts. The admin key is read by FastAPI on the host.

To let users create their own Member accounts, leave `AUTH_SELF_REGISTRATION=true` and enable **Allow new users to sign up** and **Confirm Email** in Supabase Auth. New users select **Create account** on the sign-in screen and confirm their email before joining. The member capacity and quota apply. For an admin-managed workspace, set `AUTH_SELF_REGISTRATION=false` and disable signup in Supabase Auth. The dashboard shows account emails and job counts; original images, translated images, downloads, and detailed history require ownership.

| Setting | Default |
| --- | --- |
| `AUTH_MEMBER_CAPACITY` | 50 enabled members, plus the administrator |
| `AUTH_DEFAULT_MONTHLY_QUOTA` | 1,000 submitted images per member, reset each UTC month |
| `TRANSLATION_RETENTION_DAYS` | 30 days for images and archives after a private batch finishes |

The SQLite queue gives each workspace one image per turn. The worker takes the next eligible image from the workspace that has waited longest since its last turn. Administrators can prioritize batches within a workspace. A higher priority also breaks ties for workspaces that have never had a turn. Queue positions show the current waiting order and can change as turns complete. Members can see their own position and progress, while the Admin Dashboard shows the central queue. Members can cancel a batch after its current image and retry failed or cancelled images while the originals are retained. Manual retries reuse the existing quota allocation. Cleanup removes expired private files and leaves the batch record and CSV report available.

When Next.js and FastAPI run on the same server, publish Next.js over HTTPS and keep FastAPI and optional n8n on loopback. See the deployment steps below for the production start commands.

### Run an input-folder batch from PowerShell

Set `AUTH_MODE=local` in `.env`, restart the backend if it is running, and put the images in `data/input/`. Run this from the project folder.

```powershell
.\translate_images.cmd batch
```

The launcher starts or reuses the backend, detects the source language automatically, and uses `DEFAULT_TARGET_LANGUAGE` (English by default). It shows progress and a CSV report link, then opens `data/translated_png/` with PNG copies of the results, including candidates awaiting review. Review candidates in the web workspace or through the API before publishing them.

- `data/input/` holds originals.
- `data/output/` holds approved results in their saved formats.
- `data/translated_png/` shows only PNG copies from the most recent launcher export. The launcher refreshes the folder when a batch has translated images.

The backend stores its working files under `.local/translation-state/data/` and moves earlier working files there on startup. Review status is available through the batch report.

### Run from n8n

For a completion notification, set `notification_url` in **Edit Fields** to your JSON webhook receiver. The workflow makes one POST after terminal polling for each execution, including batches ready for review or finished with errors. The JSON includes `batch_id`, `status`, `translated`, `ready_for_review`, `failed`, and `batch_url`. The translated count includes images awaiting review, approved translations, and reused translations. Set `workspace_url` to the frontend address your recipients can open. The link opens this batch after sign-in. Leave the URL empty to skip notifications. Review delivery errors in the n8n execution.

Import the [image translation workflow](workflows/image_translation.json) to submit a batch to FastAPI and track its progress in n8n.

Install n8n separately with `npm.cmd install --global n8n@2`. Start `translate_images.cmd backend` in one PowerShell window and `translate_images.cmd n8n` in another. The n8n editor binds to loopback. On first visit, create its owner account. A new setup normally stores its n8n profile in `.local/.n8n/`. Set `N8N_USER_FOLDER` to choose a profile explicitly.

1. Confirm your intended use of Google Translate and that the images can be uploaded to Google.
2. Put the images directly in data/input/. A run accepts up to 100 images by default. Use the API's files field to select a subset when there are more than 100.
3. Open [n8n](http://localhost:5678) and use the workflow editor's **Import from File** menu to open `workflows/image_translation.json`. The exported workflow is named **Image_Translate**. [n8n import instructions](https://docs.n8n.io/build/manage-workflows/export-and-import)
4. The pilot selects `ad_1.jpg`, detects its source language, and translates to English. In **Edit Fields**, set `files` to the exact filenames for this run. Set `process_all_inputs` to `true` only for an intentional run of the entire input folder within the batch limit. Use `source_language` and `target_language` to choose the languages.
5. Click **Execute workflow**. **Edit Fields1** shows the batch status, counts, and report links. Its `image_results` output includes candidate and review links, browser screenshots, and per-image errors. n8n flags failed images, paused batches, and polling timeouts as errors. The wait limit is five minutes per image with a minimum of 15 minutes. After a polling timeout, the batch status URL still shows the backend's progress. If you change the backend port, update the URLs in **HTTP Request**, **HTTP Request1**, and **HTTP Request2**. The polling node uses the batch status URL returned by FastAPI.

The imported workflow uses the local input folder in `AUTH_MODE=local`. For a signed-in workspace, upload inputs through `POST /upload` as the same member, use the saved filenames, and attach an n8n Header Auth credential containing a current `Authorization: Bearer <access token>` to the input listing, batch submission, and polling requests. Review and download private results through the signed-in web workspace.

A local API request can run a batch without opening n8n.

```powershell
$batch = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/batches -ContentType 'application/json' -Body '{"files":["ad_1.jpg"],"source_language":"de","target_language":"en"}'
Invoke-RestMethod -Uri $batch.links.status
```

Use the actual filename in data/input/. Omit `files` to select all supported images in that folder. Omit `source_language` to use detection.

## Progress, recovery, and downloads

The backend takes a local snapshot of each input and processes one image at a time. Repeating an n8n submission key or submitting the same in-progress batch returns the existing batch ID. SQLite records each attempt, the original and downloaded checksums and dimensions, processing times, and failure reasons. Only recoverable failures are retried.

Use the API to pause a batch after its current image or resume the pending work. If Google returns an access restriction or the page controls cannot be confirmed, the worker pauses that batch and stops uploads for every queued batch. Resolve the displayed reason before resuming. A restarted backend continues queued work and recovers results saved before an interruption.

### Review the translated image

When a batch reports `needs_review`, open its status URL. Each candidate has links to the original, the proposed translation, and its review endpoint. Compare the two images and check the target language, text coverage, and layout. Submit a review in [Swagger](http://127.0.0.1:8000/docs) or with PowerShell.

```powershell
$batch = Invoke-RestMethod -Uri $batch.links.status
$image = $batch.images | Where-Object status -eq 'needs_review' | Select-Object -First 1
$image.review
Invoke-RestMethod -Method Post -Uri $image.review.submit -ContentType 'application/json' -Body '{"decision":"approve"}'
```

Use `reject` if the review fails. If the report shows `UNCHANGED_OUTPUT`, inspect the original and use `already_target` only when the required text was already in the selected language. A completed batch with some failed images reports `completed_with_errors`. A batch with failures and no approved or reused image reports `failed`.

| Method and path | What it does |
| --- | --- |
| GET /inputs | Lists eligible input filenames |
| POST /batches | Queues an image batch |
| POST /batches/upload | Uploads and queues a multipart image batch |
| GET /batches | Lists recent batches |
| GET /batches/{id} | Shows counts, job history, and links |
| GET /batches/{id}/progress | Shows current counts, queue position, and pause state |
| POST /batches/{id}/pause | Pauses the batch |
| POST /batches/{id}/resume | Resumes the batch |
| POST /batches/{id}/cancel | Cancels pending work after the current image |
| POST /batches/{id}/retry | Requeues eligible failed or cancelled images |
| GET /batches/{id}/images/{position}/original | Opens the recorded original for comparison |
| GET /batches/{id}/images/{position}/candidate | Opens the image awaiting review |
| GET /batches/{id}/images/{position}/result | Downloads an approved image |
| POST /batches/{id}/images/{position}/review | Records a visual approval, rejection, or already-target confirmation |
| GET /batches/{id}/report/json | Returns a progress or final JSON report |
| GET /batches/{id}/report/csv | Returns a progress or final CSV report |
| GET /batches/{id}/zip | Downloads approved images in their saved formats after the batch finishes |
| GET /batches/{id}/png-zip | Downloads available translations as PNGs. Add `?approved_only=true` for approved results |

With the default storage settings, local batches save approved images in `data/output/<batch ID>/<image position>/`. Signed-in batches add the owner's ID between `output/` and the batch ID. The backend stores candidates, failed inputs, reports, ZIPs, and logs under `.local/translation-state/data/`. Local inputs stay in `data/input/`, and signed-in uploads use a per-user input directory under the state folder.

## Configuration

Edit `.env` in the project folder to change settings. On a fresh setup, create `.env` with any settings you want to override. Restart the backend after a change.

| Setting | Default |
| --- | --- |
| DATA_DIR | data |
| BACKEND_PORT | 8000 |
| APP_ORIGIN | http://127.0.0.1:3000 |
| AUTH_MODE | supabase |
| DEFAULT_TARGET_LANGUAGE | en |
| MAX_BATCH_SIZE | 100 |
| TRANSLATION_TIMEOUT_SECONDS | 90 |
| TRANSLATION_MAX_ATTEMPTS | 3 |
| TRANSLATION_RETRY_DELAY_SECONDS | 5 |
| TRANSLATION_HEADLESS | false |
| TRANSLATION_BROWSER | firefox (or chromium) |
| TRANSLATION_CHROME_CDP | false |
| TRANSLATION_DEBUG | true |
| TRANSLATION_NETWORK_DEBUG | false (enable for browser network event types, HTTP status and hostnames) |

For installed Chrome, set `TRANSLATION_CHROME_CDP=true` in `.env`. The backend launcher starts a dedicated local Chrome instance and each translation uses an isolated browser context. For CLI-only use, start Chrome once with the following command.

```powershell
$profileDir = Join-Path $PWD '.local\translate-chrome'
& "$env:ProgramFiles\Google\Chrome\Application\chrome.exe" --remote-debugging-address=127.0.0.1 --remote-debugging-port=9222 "--user-data-dir=$profileDir"
```

## Deploy to the cloud

Run Next.js and FastAPI on an always-on Linux host with Node.js 24, Python 3.13, and persistent storage for images and SQLite.

1. **Prepare the backend.** On a supported Linux host with Python 3.13, run these commands from the project root. The Playwright system dependency installer needs permission to install OS packages.

   ```bash
   python3.13 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   .venv/bin/python -m playwright install --with-deps firefox
   ```

2. **Set backend storage and configuration.** For example, mount a persistent disk at `/persist`, give the backend user write access, and set `DATA_DIR=/persist/data`. This keeps both images and the sibling `/persist/.local/translation-state/data/` on the disk. Set `TRANSLATION_HEADLESS=true`, `TRANSLATION_BROWSER=firefox`, `AUTH_MODE=supabase`, `SUPABASE_URL`, and `SUPABASE_PUBLISHABLE_KEY` in the backend environment. For account administration, add `AUTH_ADMIN_USER_ID` and `SUPABASE_SECRET_KEY` on the backend.
3. **Start one backend process.** On a host with an HTTPS reverse proxy on the same machine, use the command below as the service start command. Check `http://127.0.0.1:8000/health` on the host before starting the frontend.

   ```bash
   .venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1
   ```

4. **Configure sign-in.** Set `APP_ORIGIN` in the project-root `.env` to the public HTTPS address of the frontend. Configure the same Supabase URL and publishable key for both services. In Supabase Auth, set the Site URL to the frontend origin and allow its exact `/api/auth/callback` URL.
5. **Start the frontend.** From the project root, run the commands below. Configure the HTTPS reverse proxy to forward requests to `127.0.0.1:3000`. Check `/api/health` on the frontend, then sign in and translate one image to verify the workflow.

   ```sh
   npm --prefix frontend ci
   npm --prefix frontend run build
   npm --prefix frontend run start
   ```

## Test

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-test.txt
.\.venv\Scripts\python.exe -m playwright install firefox
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run lint
npm.cmd --prefix frontend run test
npm.cmd --prefix frontend run build
$env:IMAGE_TRANSLATE_RUN_BROWSER_TESTS = 'true'
.\.venv\Scripts\python.exe -m pytest -q tests
```

The browser tests run Firefox against a local mock site with synthetic images. Run a small permitted pilot with representative ads to verify the live website, rendering quality, and throughput.

[Test results and reproduction commands](TEST_REPORT.md) cover the React suite, authenticated browser workflows, and Locust load testing.

### Local performance benchmark

```powershell
.\.venv\Scripts\python.exe -B -m scripts.benchmark_progress
```

The benchmark compares the batch detail and progress endpoints with 1, 5, and 10 concurrent members and synthetic batches of 100, 50, and 30 images. It reports p50 and p95 request times and median response size using an isolated SQLite database. The browser loads image details after the batch reaches a review or final state.

The web app streams uploads to FastAPI, which stores larger files temporarily on disk. The limit is 128 MiB of images per submission, with one active upload per member and two active uploads across the workspace. If the uploader or PNG archive builder is busy, wait briefly and retry. An upload that fails validation or exceeds a quota leaves earlier inputs intact.
