# Trace browser studio

From the project root run `./start-studio` and open http://127.0.0.1:8000/.
The launcher uses the existing Python 3.14 virtualenv and Playwright Chromium.
It installs missing web dependencies from `studio/requirements.txt`.
Use a single server process. Ollama defaults to http://127.0.0.1:11435
and can be changed with `OLLAMA_URL`. Run data lives in `.studio/runs.db`
unless `STUDIO_DATA` points elsewhere.

1. Load a template, import JSON or edit the example. Supply an HTTP(S) `url`
   and natural-language goals in any additional fields. Use `sites` for extra
   URLs, `expected` for literal final page text checks, `max_steps` (1–80) and
   `timeout` in seconds (5–1800). The deadline includes approval time.
2. Public research uses read-only browser controls. For your own QA sites,
   review every displayed origin and check authorization before running.
   The local sample needs the existing fixture on port 8765. If offline,
   serve it with `.venv/bin/python -m http.server 8765 --bind 127.0.0.1 --directory fixtures`.
3. Review prompts before approving. Stop cancels the run. Resolve challenges
   in the visible browser before resuming. A headless server needs a desktop
   session to resolve challenges. Use History to reopen reports after refresh.
4. Open Results for verified actions, extracted content and screenshots. Download the QA report
   for a readable summary, or use Advanced Technical Details for the JSON export. Interactive
   screenshot links remain subject to local retention.

Campaign results use the same sections in Run History, Reports, and Screenshots & Files.
Website Display Issues means execution finished with unavailable rendering dependencies.
A critical rendering failure is reported as a visual QA failure. Open Websites, Campaigns,
or Automation Templates to browse records, then select an existing record or open a new one.
Save creates a version. Cancel and navigation prompt before discarding edits.
Screenshot capture hides typed values and explicitly protected content while preserving public selections and placeholders.
Mark custom sensitive widgets or regions with `data-private` or `data-sensitive`.
   The database retains 10 screenshots per run and 200 globally. Older links expire.

Use a trusted local machine and non-sensitive QA data. Tasks, observations and
occasional vision screenshots go to the configured inference endpoint. Logs,
tasks, evidence and templates remain on disk unencrypted. Browser controls
and request filtering cannot guarantee a website has no side effects.
Avoid untrusted origins with privileged access. The browser uses a fresh
context for each run. Only the main document is inspected. Vision informs
planning and does not independently certify results.

Run offline checks with `.venv/bin/python -m unittest studio.test_studio`
and `node studio/test_ui.js`. The optional live check
`.venv/bin/python -m studio.smoke` needs the dashboard, fixture, Chromium
and model online. It approves the fixture search click only.

## Campaign portal

Use Python 3.14 and the existing Ollama tunnel. Python's SQLite-backed queue
uses WAL, transactional claims, expiring worker leases, and durable retry
state. A single local database supports the API and separate worker processes.
Redis with a Python queue such as RQ would add a Redis daemon and a second
persistence system. For a single Mac, SQLite also keeps job transitions and
audit writes in one transaction.

```bash
python3.14 -m venv .venv
.venv/bin/python -m pip install -r studio/requirements.txt
.venv/bin/python -m playwright install chromium firefox
cp studio/.env.example .env
chmod 600 .env
.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))'
# Replace the example token in .env and configure your approved origins.
. ./.env
.venv/bin/python -m studio.qa_worker --migrate
./start-studio
```

In a second terminal, from the same project directory:

```bash
. ./.env
.venv/bin/python -m studio.qa_worker
```

Open [Campaigns](http://127.0.0.1:8000/campaigns.html) and enter the token.
Each token maps to one operator and one workspace. An operator can write
consent, recipes and campaigns for that workspace. The machine administrator
sets the deployment allowlist in both processes. Record written permission in
an origin's consent record with an expiry expressed as Unix seconds. Revoke
consent by saving an inactive version. The worker checks the latest consent
again before launch, during requests and before assertions or capture.

Use controlled, read-only SERP fixtures and synthetic data. Recipes can click
in-page controls, assert displayed text, follow approved links, check missing
elements, extract visible findings, and collect evidence. HTTP requests use
GET or HEAD on the exact approved origin. Redirects, query-bearing requests,
cross-origin assets, WebSockets, private form fields and access challenges
are blocked. Use an isolated test network for hostile or sensitive pages.
A successful run automatically records a screenshot and a sanitized HTML
snapshot. HTML snapshots are returned as plain text. Configure one origin per
campaign and keep dependent assets under that origin. The Firefox mobile
profile uses viewport and touch settings. Add an action through the recipe
builder or edit the JSON directly. A `compare` action references an earlier
`screenshot` by its one-based step number in `value`. It compares decoded pixels
with a default tolerance of zero. Set `max_changed_ratio` to allow a difference
between zero and one.

### Deterministic recipe actions

Recipes run without AI in a fresh Playwright context. Every action accepts
`timeout_ms` (100–15000, default 4000) and optional `when_visible` or
`when_hidden` selectors; a guard that is not met marks the action `skipped`,
leaving it distinct from `passed`, `failed` and `pending`.

- Navigation and tabs: `open`, `back`, `forward`, `reload`, `new` (optional
  approved URL for a new tab), `tab` (bounded wait for the tab index), `close`
  (keeps at least one tab open and returns to a remaining tab). Clicks or keys
  that open a new tab record it without switching; use `tab` to switch.
  Actions on a background tab are never silently applied to the active tab.
- Form controls: `fill` and `clear` (verified input value), `select` (native
  `<select>` matched by option label or value, then verified), `check` and
  `uncheck` (checkbox or radio, verified state; radios cannot be unchecked),
  and `key` (`Enter`, `Escape`, `Tab`, arrows, `Space`, `Home`, `End`,
  `Backspace`, optionally targeted at a selector).
- Assertions and waits: `visible`, `hidden`, `text`, `verify` (`input`/`textarea`
  value, `select` label/value, or checkbox/radio `checked`/`unchecked`),
  `extract`, `scroll`, `screenshot`, `compare` and `html`. `wait` accepts a
  backward-compatible duration in milliseconds, `condition:` one of
  `load`, `domcontentloaded`, `networkidle` or `content` (new visible text after
  a preceding click or key on the same page), `text:<literal>` on the page,
  or a selector with a state (`visible`, `hidden`, `attached`, `detached`,
  `enabled`, `disabled`, `stable`) or `text:<literal>`. Prefer these bounded
  conditions to fixed delays.
- Forms: after clicking a submit control or pressing Enter, the worker observes
  trusted event delivery and the native submit event, captures non-sensitive
  named field values, and verifies the rendered result. If HTML5 validation
  blocks submission it reports `browser_validation` with the invalid field
  messages instead of continuing.
- Files: `upload` targets an `input[type=file]` with a relative file under
  `STUDIO_QA_FIXTURE_DIR` (default `fixtures/`). `download` triggers a link or
  button and stores the file under `STUDIO_QA_DOWNLOAD_DIR` (default
  `$STUDIO_DATA/downloads/`), optionally with a relative destination in
  `value`. Both reject absolute paths, `..`, backslashes, NULs, symbolic links,
  paths outside their roots, files over 5 MB and non-regular files. Uploads
  and downloads are limited to the approved origin and record only filename,
  size and digest metadata, never file contents or URLs.

Each action entry records `state`, and a failed entry includes `error`,
`failure_category`, and `expected` / `observed` where applicable. Failure
categories distinguish `action_timeout` (one action's own timeout),
`verification` (assertion or submitted-value mismatch), `browser_validation`
(HTML5 form validation blocked submission), `campaign_timeout` (the campaign's
overall time limit), `action_error`, `authorization`, `protected_field` and
`fixture_access`. Report views display the failed action, reason and expected
versus observed values, while skipped and pending actions stay separate from
passed ones. A failed action no longer marks the campaign as `timed_out`; only
the campaign deadline does.

For regional QA, configure a named, operator-managed proxy profile in the
worker and API environments, and set the campaign's `proxy_region`. The profile
must specify an approved same-origin endpoint that returns only
`{"country":"CA"}` with the country measured by the fixture server. The worker
checks the country through the same fresh proxied context that runs the recipe.
Stored records include the named profile and observed country. Provider
traffic and billing fields are unavailable without a metering integration.
Keep credentials and real user data out of recipe JSON, consent text and
test page output. Images mask form controls, and HTML strips attributes,
scripts and private form fields. Test content outside those fields is evidence.

Schedule a campaign using `start_at` (Unix seconds) and optionally
`repeat_seconds` (at least 60). Edit `enabled` to disable future scheduling.
The queue coalesces missed intervals and serializes pending scheduled jobs
for each campaign. Queued jobs keep a snapshot of the selected recipe version.
Use the job's Cancel control to stop a queued or running job. Attempts and
audit records are retained in `.studio/campaigns.db`. Back up the database
using SQLite's online backup command or while both processes are stopped.

### Campaign API

Use `Authorization: Bearer <token>` and, for writes, `X-Studio: 1`.

| Method | Path under `/api/qa` | Function |
| --- | --- | --- |
| GET | `/health` | Database and worker readiness. Returns 503 while the worker is offline. |
| GET | `/settings` | Safe runtime settings and configured profile names |
| GET | `/overview` | Job totals, attempt outcomes and average duration |
| GET, PUT | `/documents/{domains,recipes,campaigns}/{name}` | Read or save versions. GET accepts `?version=N` |
| GET | `/documents/{domains,recipes,campaigns}` | List the latest versions |
| DELETE | `/documents/domains/{name}` | Revoke consent while retaining prior versions |
| POST | `/validate` | Validate a recipe |
| POST | `/campaigns/{name}/enqueue` | Queue a campaign immediately |
| GET | `/campaigns/{name}/reports` | Up to 100 recent campaign reports |
| GET | `/jobs?status=completed` | List or filter jobs |
| GET | `/jobs/{id}` | Attempts, source evidence and artifact names |
| GET | `/jobs/{id}/events` | Server-sent job updates |
| POST | `/jobs/{id}/cancel` | Cancel a job |
| GET | `/jobs/{id}/artifacts/{name}` | Retrieve screenshot or plain-text HTML |
| GET | `/audit?before=N` | Page backward through audit records |
| POST | `/assistant` | Return a recipe, keyword groups or evidence summary |

### Operations

Use one Uvicorn process and one browser worker. With an authorized Mac
checkout and local `.env`, stage per-user LaunchAgents with
`.venv/bin/python -m studio.launch_agents .studio/launchagents`. The generated
plists use the checkout as their working directory, keep the two processes
running after a crash, and log under `.studio/logs`. Review the files with
`plutil -lint` before registration. After explicit deployment approval, install
the plists in the operator's `~/Library/LaunchAgents` and bootstrap them in
`gui/$(id -u)`. They use the Aqua login session. Confirm the operator is signed into the
desktop and run `launchctl print gui/$(id -u)` from that account before
bootstrapping. An SSH-only session without a GUI domain cannot load these
agents. Do not retry error 5 with elevated privileges: in the controlled
probe, native launchd reported error 134, “Service cannot load in requested
session.” Reboot recovery requires the operator to log in. Both processes may
also be run in separate foreground terminals:

```sh
. ./.env && exec ./start-studio
. ./.env && exec .venv/bin/python -m studio.qa_worker
```

Check status with `launchctl print gui/$(id -u)/<label>`. Stop foreground
processes with Ctrl-C, or use `launchctl bootout gui/$(id -u)/<label>` under
supervision. A stopped worker leaves queued jobs intact. Runs interrupted by a
process crash become eligible for recovery after the lease expires. If jobs
remain queued, check the Overview worker heartbeat, start times, consent, worker output, and whether both
processes use the same `STUDIO_DATA`. Check the API with
`curl -f http://127.0.0.1:8000/openapi.json`.

For sustained host checks use `vm_stat`, `sysctl vm.swapusage` and Activity
Monitor on macOS. Each run records the worker process's peak RSS, which excludes
separate browser processes. The worker exits after its current jobs finish
when its peak RSS reaches `STUDIO_QA_MAX_RSS_MB`; the supervisor can restart it.
Measure browser RSS and system swap independently
before raising concurrency. The existing model and service settings can be kept
as-is. Per-request context, generation and keep-alive overrides are opt-in.
Investigate Ollama availability using the existing tunnel and service logs.

Run regression tests with `./test-studio`. The campaign integration tests use
loopback sockets and the installed browser binaries. Set
`STUDIO_QA_STABILITY=1 ./test-studio` to include the 100-job browser run.
Use the portal solely for authorized testing and QA by following the
applicable laws and service terms.

## Team lead specification coverage

| Section | Acceptance and evidence |
| --- | --- |
| 1. Features | Unified dashboard, campaign management, consent, audit, locale/device/schedule/profile fields, ordered recipes, queue, reports and assistant. Browser-backed tests exercised UI and API workflows. Finished attempts report outcomes, success rate, timing and worker RSS. Approved failed pages get best-effort screenshot and HTML evidence. Provider byte and cost figures are pending. |
| 2. Exclusions | Campaign scopes require an operator allowlist and active workspace consent. The controlled SERP fixture follows an owned result; redirect and cross-origin fixture requests were blocked. Ranking manipulation, third-party ad clicks and deceptive sessions are excluded. |
| 3. Architecture | Existing web frontend → FastAPI → durable SQLite queue → separate Playwright worker. A fresh two-process test ran a scheduled controlled SERP-to-owned-page job. A controlled proxy verified per-context country routing. |
| 4. Stack | Python, FastAPI, SQLite/WAL, Playwright and existing Ollama replace the proposed Node/Redis stack. macOS runs natively. LaunchAgents are the documented PM2 equivalent; PostgreSQL is future scope. DataImpulse remains credential-gated. |
| 5. Requirements | Apple M4 with 16 GiB verified over SSH. Linux Chromium and Firefox passed; a native Mac Chromium run measured one browser. Live Qwen3.5 ran through the existing service; the proposed Q4_K_M quantization and two concurrent browsers were not established. |
| 6. Installation | Virtualenv, dependency, migration and Playwright installation instructions replace fnm/Redis/PM2 steps. A temporary native Mac Python and Chromium install successfully ran the 100-job test. |
| 7. Configuration | `studio/.env.example` covers bearer credentials, origins, database location, proxy profiles, rate limits, RSS threshold and optional inference settings. Tokens are validated at startup. No authenticated provider profile was available for acceptance. |
| 8. Running | Foreground API and separate worker commands, LaunchAgent instructions, health and log checks. Test observed HTTP 503 before worker start, readiness afterward, and a worker failure line. Native Mac startup, staged LaunchAgent syntax, and isolated crash recovery verified. Temporary user-domain bootstrap returned error 5. Native launchd logs identified error 134, a session mismatch. GUI supervision and reboot recovery remain open. |
| 9. Structure | API, browser worker, SQLite migrations, assistant, shared validation and web assets live in `studio/`. Production code and native startup use the existing checkout. |
| 10. Proxy | Per-context profiles support a private mode-600 file and an approved regional diagnostic route. Controlled proxy and gateway TCP checks passed. Authenticated IPify connectivity passed with proxy CONNECT 200 and IPify 200. Region and provider-reported usage or costs require separately approved read-only endpoints. |
| 11. Ollama | Live Qwen recipe draft, keyword grouping, and evidence summary passed. Requests accept context, generation and keep-alive values. Scheduled browser jobs recorded zero inference; Read-only status polling observed the model load during normal acceptance inference and unload at idle. Existing service settings and quantization were preserved. |
| 12. Worker | Fresh headless browser/context per attempt, allowlist before launch and per request, cleanup, retries, cancellation, timeouts, shared concurrency and rate limits. Focused tests covered failed-run artifacts, redirection and retry, active consent revocation and bounded timeout. Artifacts are unavailable when no approved capture is possible. |
| 13. API | `/api/qa` equivalents expose campaign create/list/read/run/report, consent create/list/revoke, job details, and audit reads. Also exposes recipes, artifacts, status stream, assistant and readiness. Existing API/UI evidence plus the live scheduled test covered these paths and cross-workspace denial. |
| 14. Data | SQLite-backed users/workspaces, versioned domains/recipes/campaigns, jobs, attempt outcomes/timestamps, artifacts, proxy observations, and audit. Domain approvals are server-timestamped, including historical migration from audit. IDs and artifact URLs derive from scoped keys and routes. Integrity, foreign-key, migration reopen, and modification/replacement checks passed. |
| 15. Testing | Native Mac run finished 100 jobs and audited 101 attempts. Also verified controlled proxy country, scheduled SERP-to-owned artifacts, retry/timeout, dashboard failure visibility, allowlist enforcement and zero worker inference. Provider session and ZIP billing are open. Ollama idle unloading was observed through read-only status polling. Native process, swap and worker log checks are documented. |
| 16. Scaling | Tested at one browser. The 100-job run showed stable swap, automatic retry and complete audit. Two/four browsers, pooling, multi-host dispatch and predictable provider cost remain unverified. |
| 17. Security | Scoped bearer credentials, consent expiry/revocation, origin validation, blocked cross-origin fetch and redirect targets, per-campaign/profile limits and append-only audit/attempt rows. No audit-write API. SQLite replaces Redis and its password requirement. Process-level egress isolation is a deployment responsibility. |
| 18. Troubleshooting | Documented worker heartbeat, boot/supervisor logs, SQLite queue recovery, model tunnel, memory and swap controls. Real readiness transition, failure log, and stale-lease recovery tested. Remote service restarts and launchd reboot recovery were outside acceptance scope. |
| 19. Use terms | README limits use to authorized QA with documented consent and applicable terms. No separate license grant is inferred from the guide. |
| 20. Acceptance | Controlled local, single-worker QA passed with the approved Python substitutions. Provider region and billing, unattended macOS supervision, and higher concurrency remain open. Unified dashboard, responsive evidence and cross-page theme persistence verified in Chromium. |

### Final focused verification

- `studio.test_acceptance.DeploymentAcceptance` exercised separate Uvicorn and
  worker processes, native recipe execution, scheduled dispatch and recurring
  cursor, approved failure evidence, success rate, dashboard failure visibility,
  consent editing, and workspace isolation.
- The opt-in `STUDIO_QA_LIVE_ASSISTANT=1` run returned a validated draft, grouped
  both supplied localization terms, and cited the verified report step over
  the existing Ollama tunnel. It used a controlled fixture and test-only state.
- `studio.test_acceptance.MigrationAcceptance` checked approval backfill across
  reopen, SQLite integrity, and the default per-campaign/per-profile job gap.
  Focused campaign regressions covered queue admission, cross-origin subrequest
  denial without traffic or artifacts, redirect retry, timeout, revocation,
  and controlled proxy/visual behavior.
- Prior native Mac evidence measured 44.72 seconds for 100 jobs, 278.84 MiB
  sampled peak browser RSS, and 0 MiB swap. That run used one Chromium worker.
  The operator's independent visual replay completed in 2 seconds with three
  verified actions, 0% changed pixels and zero Ollama calls.

### Live workflow regression

The saved 30-objective fixture run previously took 19.31 seconds. Replaying
it through the existing Ollama tunnel completed all 30 objectives in
19.66 seconds, with one model call, 12.62 seconds of measured inference and
5.05 seconds of measured browser operations. This was a local browser replay
against the existing model service.

The full Linux verification passed 124 Python tests and the dashboard
JavaScript suite. The 100-job run took 202.51 seconds. It produced 99
successful jobs and one expected redirect rejection after retry, with all
101 attempts audited. Worker peak RSS was 262.14 MiB at both measurements,
and the test found zero remaining direct worker child processes. These
measurements allow for a brief concurrent live replay and do not establish
Mac M4 swap stability.

### Remaining production acceptance checks

On the Mac, first record the hardware identity. Run the existing controlled
100-job workload only on that host for this acceptance check. Use a scratch
database to keep the test separate from the deployment.

```sh
sysctl -n machdep.cpu.brand_string hw.memsize
test_data=$(mktemp -d)
STUDIO_DATA="$test_data" STUDIO_QA_STABILITY=1 .venv/bin/python -m unittest -v \
  studio.test_qa.CampaignTests.test_stability_100_controlled_jobs
```

On Darwin the test reports sampled browser-process RSS and system swap.
It samples the Chromium process tree every 0.5 seconds and checks for residual
browser processes. Summed RSS can count shared pages in multiple processes.
System swap can include unrelated host activity. Compare baseline, sampled
values, and final swap alongside the browser peak. The workload uses only
loopback test pages and does not call Ollama.

The follow-up Chromium checks passed for Back, Forward, Reload, numeric DOM
values, a negative element assertion, and an explicit conditional fallback.
The dashboard check passed for token rejection and login, overview, recipe
building and validation, JSON import and export, saving, live run status,
both artifact viewers, run and campaign report downloads, status filtering,
audit inspection, job cancellation, consent revocation, and sign-out. The
assistant UI used a controlled model response. The earlier suite covers stale targets,
ordering and independent evidence, input versus visible results, structured
and multi-page extraction, review contradictions, bounded recovery, timeout,
cancellation, and visual comparison. Interactive requests can mark an action optional or guard it with a simple
observed visibility, presence, or enabled-state condition. An `otherwise`
branch runs only when the preceding test selects it. Conditional clicks
are checked again after operator approval. Unsupported required conditions fail validation before browser work starts.
Unsupported optional actions are skipped. Native dropdown branches match enabled options on a uniquely named menu.
Interactive screenshot comparisons use the last two explicitly requested
lossless captures and report the proportion of changed pixels. Ask to
`compare the screenshots`, `verify the screenshots match`, or
`verify the screenshots differ`. Matching uses exact decoded pixels.

For the DataImpulse check, use an authorized profile and a controlled,
same-origin diagnostic endpoint. Record the UTC time, the expected and returned
country, and the result of the proxied request. Use the plan's read-only usage
or spending view to record the units and reporting window. For a shared plan,
report aggregate usage separately from the individual request unless the
provider exposes a matching session or other reliable attribution.

Read-only SSH confirmed Darwin arm64, Apple M4, 16 GiB, and **0 MiB swap
used** before any browser workload. The DataImpulse gateway accepted a TCP
connection in 0.530 seconds. This measures network reachability only. No
local account credentials, approved region, or billing access were available
for an authenticated probe.

The isolated Apple M4 Chromium workload finished in **44.72 seconds** with
99 successful jobs and one expected redirect rejection after retry. The
test verified all 101 attempts and their audit records. Across 88 samples,
the browser process tree peaked at **278.84 MiB RSS**, and swap used stayed
at **0 MiB** during the workload and after cleanup. Worker peak RSS went
from 70.36 to 81.66 MiB. No worker child processes remained, and the
temporary deployment was removed. The workload used one worker and zero
Ollama calls. The result applies to the controlled Chromium fixture and
one-browser concurrency.


### Unified dashboard and private proxy input

The interactive browser at `/` and QA management at `/campaigns.html` use the
same sidebar, responsive layout and local theme preference. QA bearer tokens
stay in the campaign page's memory. Search and pagination cover the loaded
results, and the audit page can load older records. Model settings in the
assistant apply to a single request.

From a local terminal in the project, enter the DataImpulse proxy username
and password through hidden prompts:

```sh
.venv/bin/python -m studio.proxy_diagnostic --configure dataimpulse
```

The command stores the profile in `.studio/dataimpulse.json`, Git-ignored with
mode 600. An operator can point the API and worker at an approved file with
`STUDIO_QA_PROXIES_FILE`. Proxy passwords remain server-side. The command
below runs only the documented IPify connectivity probe and emits a redacted
result. A separately approved HTTPS endpoint and expected country are
required before opting into `--check-region`. Provider usage and costs require
separately authorized account evidence.

```sh
.venv/bin/python -m studio.proxy_diagnostic dataimpulse
```

Chromium verified desktop light/dark rendering, mobile evidence without
horizontal overflow at 390 px, cross-page theme persistence, campaign
creation and scheduling, consent, JSON recipe edits and validation, live
status, cancellation, report and evidence views, audit and assistant inputs.
The interactive workspace replay and deterministic campaign browser runs
passed. The private-file proxy flow passed with a controlled local proxy.

### Mac finishing verification

An isolated native M4 checkout launched via `./start-studio`, passed native
`plutil` checks for both staged LaunchAgents, and ran the API and worker
crash-recovery workload. The API crash preserved the queued job. After a
worker crash, lease recovery finished in **37.35 seconds** with one
interrupted and one completed attempt, no duplicate job, and no surviving
browser children. Graceful worker shutdown cleared readiness. Swap remained
**0 MiB**, and the scratch deployment was removed. The GUI launchd domain
was unavailable in the verified SSH session. A disposable bootstrap in the available user domain returned launchctl
error 5 before registration; cleanup confirmed no test agents remained.
Production Aqua agents require an interactive user login. Supervisor-driven
restart, persistent registration, and reboot recovery remain maintenance
gates. A separate read-only Ollama snapshot showed zero loaded models;
the runtime unload policy remains outside this test.

### Consolidated production acceptance

`STUDIO_QA_LIVE_ASSISTANT=1 ./test-studio` passed **148 Python tests** with
zero failures, plus the JavaScript dashboard suite, in **109.10 seconds**.
The previously verified 100-job workload was the sole opt-in skip.
This pass exercised real Chromium dashboard workflows, matching and changed
visual results and a rejected mismatch, deterministic QA, and the live
Ollama assistant's recipe, keyword, and report modes. The isolated process
crash check recovered in **37.49 seconds** with one completed attempt and
no duplicate job. It also verified scheduled dispatch, failure evidence,
SQLite integrity, audit protections, and workspace boundaries.

The approved IPify connectivity test had already recorded CONNECT 200 and
IPify 200. The final suite used controlled fixtures. Provider region and billing
are pending separate endpoint and read-only access approval. On the Mac,
a minimal valid disposable plist reproduced bootstrap error 5; native launchd
recorded error 134, “Service cannot load in requested session.” At inspection
the console user was `root` and the operator's GUI launchd domain was absent.
The staged Aqua agents need a desktop login before testing temporary
supervision. Persistent installation and reboot remain maintenance gates.

For the maintenance acceptance run, validate the staged files in the desktop
session and test disposable KeepAlive services before installing production
agents. Record a queued loopback job before the approved restart. After the
operator logs back in, check both GUI-domain labels, authenticated readiness,
and the queued job's terminal attempt and audit trail. Confirm browser
cleanup and the absence of a duplicate completion. Preserve the shared
Ollama service configuration and existing database location.

After the live assistant checks, read-only Ollama status polling observed one
loaded model with an advertised expiry and then its disappearance during the
idle window. The check used the existing keep-alive behavior and made no
configuration changes or forced unload request. The disposable launchd probe
was cleaned up. No persistent agents were installed and no reboot was initiated
during this review.

### Website dependencies and persistent sessions

Campaign consent accepts an optional `resource_origins` list. Each entry
must also appear in the operator allowlist. This grants static dependencies
only. Scripts, styles, images and fonts may carry bounded cache-version
parameters on matching file types. Top-level and frame navigation keep the
original exact-origin policy. All redirects remain blocked. Optional blocked
resources produce a degraded-rendering indicator and counts by type. A run
still fails when an assertion or critical authorization check fails.

Interactive exports include an `execution_report` with separate verified
actions, extracts, skips, failures and unresolved requirements. The existing
review and screenshot history remain available from the evidence panel.

Session cookies expire after seven days. The database stores fingerprints
and token rotation revokes the corresponding session on its next use.
Active event streams recheck authorization before publishing updates.
Cookie-backed mutations require the existing studio header and validate
the request origin when supplied.

The authorized Workotick homepage check completed in 7.316 seconds and saved
two artifacts. Rendering was degraded with 27 optional blocked resources.
The controlled dependency fixture verified that an approved external
versioned script ran and a sensitive query was blocked before transmission.

The consolidated regression run recorded 157 passed, one failed, and two
skipped. The failure was a dashboard test that read the theme before the
deferred script initialized. After switching it to a waiting assertion,
the dashboard and interactive browser replays both passed. The final
session tests passed across a Chromium restart and a fresh backend listener
using the same SQLite database. The skips were Firefox in this environment
and the opt-in 100-job benchmark.


### Campaign rendering requirements

Consent supports `resource_origins` for static dependencies and `resource_rules`
for narrower exceptions. Each rule has an operator-approved `origin`, a
`path_prefix`, permitted resource `kinds`, optional `query_keys`, an `exact_path` toggle, and an
optional `required` flag. Fetch and XHR rules and query overrides need a
path scope. Default version keys cover versioned file paths. Image optimizer
requests can reference an origin-relative static image with bounded numeric
width and quality. Sensitive parameters, external optimizer sources and
redirects remain blocked.

Stylesheets, scripts and fonts are critical by default. Use exact
`optional_scripts` URLs for confirmed non-rendering scripts. This declaration
classifies a blocked script and grants no network access. Use `required` to make
an image, media or narrowly scoped data dependency critical. Visual captures
wait for the browser load event, fonts, visible images and a short quiet window,
bounded by the render deadline and the enclosing job timeout. On failure,
diagnostic captures may be available under the failure artifact name.

The controlled Chromium comparison matched the direct-rendered SPA reference
pixel for pixel. It verified a deployment-version stylesheet, scoped JSON
fetch, web font and visible lazy image. A separate fixture verified that
a blocked stylesheet fails visual QA and produces no final screenshot.

The authorized Workotick read-only run took 2.447 seconds of browser time,
including 516 ms settling. The final capture showed the styled homepage.
The worker measured one applied stylesheet, five loaded web fonts, two
decoded images and zero broken visible images in the viewport. Rendering
remained degraded because some optional requests were blocked or failed.
The isolated run explicitly classified two analytics script URLs as optional
without allowing their traffic. Production consent records were preserved.

### 2026-12-18 checkpoint acceptance

The live checks below used authorized local Chromium fixtures. Third-party scenarios from the previous day were reproduced with equivalent controlled page content. The configured Ollama endpoint at 127.0.0.1:11435 was unreachable. Interactive runs that required planning used a controlled planner selecting observed validated alternatives; it could not grant a positive semantic verdict. Therefore planner call counts and browser durations are actual, but model inference latency is unmeasured. No provider, Mac or Ollama settings were changed.

All ten saved campaigns were replayed through the running API and worker, with the existing active loopback consent. The 33-action replay matched the saved recipe. The 20 interactive scenarios used real browser execution and persisted evidence; the mismatch, invalid form, failed assertion, timeout and cancellation are intentional negative outcomes.

| Interactive scenario | Run ID | Outcome | Browser ms | Controlled planner calls |
|---|---|---|---:|---:|
| Advanced 30 objectives | `5351809392cb41ab88abfdf9a72c5b4a` | completed | 3717 | 1 |
| Optional/conditional | `01dde2c978fc47ac83f9d16c1461fede` | completed | 2243 | 0 |
| Tab, reload, history | `3ba25c505dde47059c278ab4a8ecb3d8` | completed | 803 | 0 |
| Explicit URL and history | `ac04aaeb997545d5934e7d7fb73a21d1` | completed | 511 | 0 |
| Negative restrictions | `d943d3c212ca4587b1bda59c3054114c` | completed | 356 | 5 |
| Multi-field registration | `9c538f473bf24c1e9ad47aef7bb38129` | completed | 1014 | 12 |
| Five book records | `cae9a1b61a824a2c9c11cc279c6775ab` | completed | 374 | 0 |
| Pagination and title comparison | `3d5318a807904001825b2c493b51debb` | completed | 362 | 0 |
| Three quotes with authors/tags | `e1595afcd9d1491e8e07548f9b03fd73` | completed | 189 | 2 |
| Navigation links and provenance | `3f7136f7d3b64b7192e482ce43000925` | completed | 189 | 2 |
| Read-only scrolling | `7ab59f86e0d345f59c2553e0bf75aabc` | completed | 274 | 0 |
| Heading and negative assertion | `ca2fd233cc134eb1b6f7144cd436c4e1` | completed | 170 | 3 |
| Reload visual comparison | `eddb8a7326504aa1895b1e79e21f42e6` | completed | 319 | 0 |
| Dynamic condition and assertion | `c658adb66e844791a98efa72e599723a` | completed | 486 | 3 |
| Natural-language search | `57d217042fd54341ab247e67e5e279b3` | completed | 478 | 0 |
| Multi-selection and verification | `54747b1403de4fbe95f4382e694d90bc` | completed | 536 | 7 |
| Structured tables | `413f9e683d2e432e950bfbff5f91513d` | completed | 174 | 2 |
| Present conditional | `139736c4378d4763bf5e7611d52ebb27` | completed | 571 | 1 |
| Changed screenshot | `987936c6f1c64e38aef9eaa5cfef918f` | completed | 371 | 0 |
| Mismatched visual expectation | `c6587176fff74e438e76c369d9bf2565` | partial | 396 | 0 |

| Saved campaign replay | Run ID | Outcome | Completed actions | Time (ms) |
|---|---|---|---:|---:|
| Advanced 33 actions | `a3bd7e429c7247f9b4695884c0672c05` | completed | 33/33 | 4030 |
| Partial checkbox confirmation | `e9799d5d425748bda5c8773d154cc3f8` | completed | 17/17 | 1764 |
| Keyboard controls | `0b0afd22f2af45afb5960cea1953e40e` | completed | 14/14 | 1686 |
| Conditional waits | `93aeeebc677342b5948251949f23d5e8` | completed | 13/13 | 1701 |
| Navigation | `b8b7b971015b40e99529a7ae1f09dfe6` | completed | 18/18 | 1908 |
| File handling | `3615ff429760440688012057335020cb` | completed | 7/7 | 1708 |
| Invalid form | `2c25b49ffabd48349a999ef1e83b1c0b` | failed | 2/4 | 846 |
| Failed assertion | `2fb9808664734a9bade17b1b391372f3` | failed | 7/9 | 1156 |
| Campaign timeout | `f73fa55df6de41cb8c7125b1c81a8b7b` | timed_out | 2/5 | 19497 |
| Running cancellation | `d8399dbcfcfe4d55981c419425744130` | cancelled | 1/5 | 1169 |

All campaign replays had zero inference. The 33-action baseline was 5,826 ms with worker peak RSS 61,108,224 bytes; the fresh replay measured 4,030 ms and 52,764,672 bytes. The interactive 30-objective run measured 4,528 ms wall time, 3,717 ms browser time, one controlled planner call and zero rejected plans. The prior real-model run measured 19.66 seconds, 12.62 seconds inference and 5.05 seconds browser operations, so total times are not a like-for-like model performance comparison.

The live dashboard confirmed structured name/price/availability with source URL, confirmed versus undisplayed checkbox fields, verified transfer names and byte counts, distinct HTML filenames, and timeout/cancellation screenshot and HTML evidence. Timeout capture reserves up to 650 ms of the configured execution deadline; capture and authorization checks are bounded by the original deadline.

Final consolidated regression: 170 Python passed, 0 failed, 1 skipped (studio.test_qa.CampaignTests.test_stability_100_controlled_jobs), dashboard JavaScript passed, 134.91 seconds. The initial full run exposed a test assumption that filtered audit evidence retained dense positional indices; the updated regression asserts the real transmitted ledger index and independently checks the complete persisted proofs. The final suite passed.

Run History terminal-row update was verified through the dashboard in run `2ccf338543fa4e85b848aabb70705078`. The local API and independent worker were restarted with the original environment and SQLite integrity returned `ok`. The authorized loopback fixture server is available on port 8765.


#### Real-model re-verification after restoring Ollama

The original saved 30-objective interactive instruction and three previously failing local instructions were replayed through the running dashboard API using the configured `qwen3.5:9b` model, without changing model settings. All completed.

| Scenario | New run ID | Total seconds (old → new) | Inference seconds (old → new) | Model calls (old → new) | Rejected plans (old → new) | Verified objectives |
|---|---|---:|---:|---:|---:|---:|
| Original 30 objectives | `7362aa3433d14197b4d80577a1231dee` | 19.321 → 23.653 | 14.010 → 11.979 | 1 → 1 | 0 → 0 | 30/30 |
| Tab, reload and history | `5c11694871ff4c22934c8792e62cad42` | 18.514 → 5.295 | 16.613 → 0 | 2 → 0 | 2 → 0 | 14/14 |
| Explicit navigation | `7214add1966246edb90e1c8025aaffe2` | 13.364 → 3.690 | 12.110 → 0 | 2 → 0 | 2 → 0 | 9/9 |
| Negative restrictions | `4e93c32cc78d42f6a6f72fb91cf42725` | 44.329 → 2.929 | 42.709 → 0 | 6 → 0 | 0 → 0 | 5/5 |

The 30-objective run's measured browser time was 7.574 seconds versus the exact saved baseline's 3.845 seconds. Total wall time was higher despite lower inference latency. These individual measurements do not establish a throughput regression. The three representative formerly failing workflows completed deterministically. No further code modifications or regression reruns were necessary.
