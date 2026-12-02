# Image Text Translate

Translate text inside JPG, JPEG, PNG, and WebP images. Next.js provides the workspace, FastAPI queues the jobs, Playwright runs Google Translate in a browser, and SQLite records progress, reviews, and history. You can submit jobs through the workspace, a Windows input-folder command, the API, or the optional n8n workflow.

## Start on Windows

Install Python 3.13 with the Windows Python launcher and Node.js 24 with npm. The following commands use the existing project-root `.env` or create one for a fresh, single-user workspace.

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

### Restore a copied workspace

Keep the project-root `.env`, `data/`, and `.local/translation-state/` together. If `DATA_DIR` points outside this checkout, update it to an existing restored folder. The matching state directory lives under `.local/translation-state/<data folder name>/` alongside that data folder. Restore the SQLite state and its corresponding image folders together with the backend stopped. A copied output folder by itself does not restore batch history. For signed-in history, use the same Supabase project and account. If Windows reports missing paths while copying inputs or saving results, use a shorter parent path for the project or `DATA_DIR`.

## Run a batch

### Run in the browser

1. Open the workspace. Sign in if your `.env` uses Supabase.
2. Add images or a folder using the picker, drag and drop, or paste from the clipboard. Select the source language or use automatic detection, then choose the target language.
3. Submit the batch. FastAPI snapshots the originals, queues the images and processes one at a time. The worker uploads each image to Google Translate, downloads the candidate, and checks that the image matches the translated preview.
4. Compare each candidate with the original. Approve or reject it, or mark the original as already in the target language when applicable.
5. Download individual PNGs, a ZIP, or the CSV report. Use **History** to reopen a batch. A paused batch shows the reason and can be resumed from the workspace.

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
| `AUTH_TURNSTILE_SITE_KEY=...` | A Turnstile challenge after enabling CAPTCHA in Supabase and adding the matching secret there |

Supabase controls rate limits, signup availability, and verification emails. Configure [custom SMTP in Supabase](https://supabase.com/docs/guides/auth/auth-smtp) to deliver confirmation and reset emails to users outside your Supabase project team. For a shared deployment, use an HTTPS `APP_ORIGIN`, allowlist its callback, and keep the FastAPI service and workspace folders private to the host. Supabase Auth stores accounts only. Images and reports stay on the machine running Image Translate, and SQLite records the owner of each batch.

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

For shared hosting, publish the Next.js app over HTTPS and keep FastAPI and n8n bound to loopback. Route public traffic only to the frontend.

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

Use `reject` if the review fails. If the report shows `UNCHANGED_OUTPUT`, inspect the original and use `already_target` only when the required text was already in the selected language. A completed batch with some failed images reports `completed_with_errors`. A batch with failures and no approved or reused image reports `failed`. The ZIP contains only approved images and approved reuses.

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
| GET /batches/{id}/images/{position}/original | Opens the recorded original for comparison |
| GET /batches/{id}/images/{position}/candidate | Opens the image awaiting review |
| POST /batches/{id}/images/{position}/review | Records a visual approval, rejection, or already-target confirmation |
| GET /batches/{id}/report/json | Returns a progress or final JSON report |
| GET /batches/{id}/report/csv | Returns a progress or final CSV report |
| GET /batches/{id}/zip | Downloads the completed batch's translated images |

Approved images go to `data/output/<batch ID>/<image position>/`. The backend stores review candidates, failed inputs, reports, approved ZIPs and debug logs under `.local/translation-state/data/`. Original input files stay in `data/input/`.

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

## Hosted pilot

The Cloudflare Worker serves the frontend and calls the FastAPI service on Render. The Render Blueprint uses the native Python runtime and runs a headless Chromium startup check during the build. For an existing Render service, sync the Blueprint or update its runtime, build command, and start command in the dashboard. The free Render service has temporary storage. Use persistent storage for any workspace whose images or history must survive a restart.

Set the public frontend URL as `APP_ORIGIN` and add its `/api/auth/callback` URL to Supabase. Keep the Supabase secret key in the Render service settings if you use account administration. The Worker needs the backend URL, Supabase URL, and publishable key.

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
