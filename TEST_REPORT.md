# Image Translate test report

## Native workflow verification on December 2, 2026

| Check | Result |
| --- | --- |
| Pytest on Windows, including the production browser workflows | 75 passed |
| Frontend component tests | 13 passed |
| Backend statement coverage | 86% |
| Frontend ESLint, TypeScript, and production build | Passed |
| Windows launcher | Started FastAPI and Next.js, reused both on a repeat launch, and served the local workspace |
| Native Chrome CDP | Uploaded a generated fixture, verified its translated preview, and saved the download |
| n8n 2.49.7 | Imported and ran the workflow, reached review, approved the result, and downloaded the approved ZIP |

The browser checks used a simulated translation provider and a local identity provider. Hosted Supabase and live Google Translate were outside this test run.

## November 28 baseline

November 28, 2026 · Backend 0.4.3 · Windows

The local regression and load tests used generated images, disposable SQLite workspaces, a simulated translation provider, and a local HTTPS identity provider. Locust exercised FastAPI directly over loopback. Playwright exercised the production Next.js build through the browser.

## Regression results

| Suite | Result |
| --- | --- |
| Pytest backend, authorization, queue, validation, and mock-provider browser tests | 70 passed |
| Playwright full application workflows | 2 passed |
| Vitest and React Testing Library | 6 passed |
| Backend statement coverage | 86% |
| Frontend production build, TypeScript, and ESLint | Passed |

| Checklist | Verified behavior |
| --- | --- |
| B01–B08 | Health, valid and corrupt uploads, language selection, 100-file limit, 128 MiB limit, distinct batch IDs, and duplicate submission |
| B09–B14 | Failure status, PNG and ZIP contents, CSV filename and status, private history, and restart recovery |
| A01–A05 | Correct and wrong passwords with the simulated identity provider, invalid and expired JWT rejection, and unauthenticated API denial |
| A06–A10 | Admin and member sign-in, member denial at the admin API, disabled accounts, and password recovery with the original browser verifier |
| A11–A14 | Denied cross-member image, history, and ZIP access, plus logout and session revocation |
| F01–F08 | Login and admin rendering, language selection, image and folder pickers, paste and drop, and translation submission |
| F09–F16 | Progress, result previews, downloads, history, dark and light mode, 390-pixel layout, errors, and logout |
| Q01–Q05 | Concurrent member submissions, queue order, waiting while the worker is busy, cancel, and continued processing after failures |
| Q06–Q10 | Browser disconnect and retry, backend restart recovery, duplicate prevention, one active worker claim, and fair turns across 100-, 50-, and 30-image batches |

The upload check sent 100 synthetic PNGs totaling 126 MiB through the frontend handler and FastAPI. A chunked request exceeding the upload cap returned 413. The ZIP check read all 100 PNG entries and verified archive integrity.

## Locust results

Each member submitted one batch containing one fixture image, repeated the submission key, and polled progress and history. Multi-member stages also checked that access to another member’s batch, original, and ZIP was denied. The five initial stages ran for 15 seconds each.

| Members | Requests | Errors | Progress p95 | History p95 | Batches reaching review |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 21 | 0 | 35 ms | 19 ms | 1/1 |
| 5 | 121 | 0 | 56 ms | 52 ms | 5/5 |
| 10 | 248 | 0 | 88 ms | 72 ms | 10/10 |
| 25 | 550 | 0 | 130 ms | 100 ms | 25/25 |
| 50 | 952 | 0 | 170 ms | 140 ms | 50/50 |

The 60-second 50-member run completed **4,012 requests with zero errors**. Progress p95 was **130 ms** and history p95 was **110 ms**, both below the 500 ms target. All 50 batches reached review, all 50 repeated submissions returned their existing batch IDs, and all 150 cross-member access checks were denied. The application process stayed up throughout the run.

The staging backend reached 97.0 MiB sampled RSS and ended at 93.7 MiB. Peak sampled CPU use was about 4.2 logical cores. The worker processed one translation at a time with a simulated provider. Live provider throughput, hosted Supabase email delivery, and production capacity over longer runs remain unverified.

The n8n regression checks the exported workflow graph. Its HTTP nodes target local mode. Execution against a Supabase workspace requires an authenticated workflow.

## Live Linux worker release check

On December 1, 2026, a previous Linux backend run used headless Firefox against Google Translate. The test used explicit source languages and an empty output directory.

| Input | Languages | Observed result |
|---|---|---|
| `ad_10.jpg` | Spanish → English | The download had the same pixels as the original. Validation rejected it. |
| `germentext.jpeg` | German → English | Google reported that it could not detect text. The worker recorded a translation error. |

Neither command published an output image. These results exercise failure handling. A successful live Linux translation and a signed-in test on the deployment host remain pending. Repeat with the same inputs on that host, inspect the translated text against the manual reference, and reopen the approved download from History after a restart before opening the pilot.

## Reproduce the checks

From the project root in PowerShell.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-test.txt
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run test
npm.cmd --prefix frontend run build
New-Item -ItemType Directory -Path .local -Force | Out-Null
$env:IMAGE_TRANSLATE_RUN_BROWSER_TESTS = 'true'
$env:COVERAGE_FILE = Join-Path $PWD '.local\.coverage'
.\.venv\Scripts\python.exe -B -m pytest -q --cov=backend --cov-report=term
.\.venv\Scripts\python.exe -B -m scripts.load_test --seconds 15
.\.venv\Scripts\python.exe -B -m scripts.load_test --users 50 --seconds 60
```

The browser tests use the Playwright Firefox build. Install it with `.\.venv\Scripts\python.exe -m playwright install firefox` if it is missing.
