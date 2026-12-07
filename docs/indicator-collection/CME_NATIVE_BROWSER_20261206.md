# CME v6 normal Chromium renderer — 2026-12-06

**2026-12-08 LIVE REGRESSION UPDATE:** The latest improved CN v6 was
explicitly run **once** and **succeeded for all 8 of 8 observed meeting
tabs**, compared with the 2026-12-06 3-meeting partial failure described
below. Exit0, 171 actual browser requests, complete checkpoint, 48 current
rate bins, locally generated daily JSON and historical CSV. Source display
time is not promoted to a verified `source_event_at`; returned quality
is `manual_review_required`, trading false. No live KO, DB or operating
authorization. One successful run also does not prove the N-1 reset
branch was exercised. See [actual execution log](../../.ai-context/phases/phase-02/2026-12-08-fedwatch-cn-live-once.md).

Reference: https://github.com/zuowood1234/cme-fedwatch-tracker/blob/main/scraper.py
(blob 8f168fa2db06de4975630cb6146376a1a198cc73), fetch_data.py and
.github/workflows/daily-update.yml. The README declares MIT, but the root
listing did not contain a LICENSE file; this is an independent implementation
of the observed browser workflow, not a verbatim copy.

Previous live diagnosis: 66 observed request attempts, 9 allowed and 57
locally blocked (23 scripts, 17 stylesheets, 14 images, 2 media, 1 other),
one pageerror, QuikStrikeTools 200 but no view/table, 180 s timeout.
No supplier 401/403/429 was observed. The blocking is a plausible cause,
not yet proven by a post-change live run.

Current v6: normal Chromium launch/new_context, 1920×1080, optional headed
diagnostic, browser-owned redirects and resources, DOM discovery across
provider frames, 60 s parent/180 s widget/30 s meeting timeout. No CDP
Guard, DNS override, context.route, POST body interception or service-worker
blocking. Passive host counts, console categories and navigation; no general response
status monitoring. Only actual provider document errors are terminal; preserve
Retry-After and ignore optional resource HTTP failures; no raw session URLs or cookies. Request count is observed rather
than a hard pre-request limit. No change to the 24h start budget or production
authorization. Legacy versions and parent-only probe are intentionally
unchanged, as are independently restricted production egress and storage
permissions. A normal browser must not be run with unrestricted access
to sensitive internal infrastructure in production.

Fixture tests use loopback HTTPS and test-only DNS mapping; the external
script is required to trigger the widget transition. A stale meeting is
rejected by SchemaChanged, invalid provider postback is rejected by response
and data validation rather than by pre-request body interception.

Follow-up: optional same-provider image 403 and XHR 401 fixture verifies
that ordinary page rendering can still yield all eight valid meetings.
No live request was made for this change.

Final CN live capture (2026-12-06 09:52:35 UTC): parent and QuikStrike
view loaded, EASE and probability table visible, 163 browser requests,
3 meeting iterations completed, then SchemaChanged("FedWatch selected meeting
did not update"). No application interception; no completed JSON/CSV or DB
snapshot written. Diagnostic evidence does not distinguish a failed ASP.NET
postback from delayed rendering or a changed displayed-date parser. The
parser can also fall back to the *desired tab label* when page metadata is
absent; that fallback must not be taken as independent proof of a fresh view.
The meeting transition wait was subsequently increased from 12s to **30s**
without another live attempt. Headless browser mode remains unchanged.

Post-live offline-only follow-up: completed meeting verification no longer
uses the intended tab label when visible meeting-date metadata is missing.
The visible meeting-info date and visible date indicator must provide the
same date when both exist. On a 30-second selected-meeting update timeout
for meeting N>1, the collector attempts to load meeting N−1, then forcibly
retries meeting N once (including when the N−1 reset itself merely times out).
Explicit provider denial or structural errors abort. This recovery does not
duplicate the N−1 result. The first meeting cannot use this rollback strategy. Indexed clicks,
loading scope, iframe discovery, Chromium mode and other selection policies
remain unchanged. No additional external CME request was made.

Additional frame/table compatibility refinement: scan every frame regardless
of host for the displayed EASE/500+ character criterion, require meeting links
to avoid mistaking a parent banner for the widget, and validate the selected
frame's QuikStrike origin before clicking or extracting financial data. Locate
the target rate table by a whitespace/case-tolerant `Target Rate (bps)` heading
without also requiring a separate `PROBABILITY` header. Headless/Headed mode
is unchanged. No live CME request was made for this refinement.

Additional reference-alignment changes in this working tree:

- Reference Mac/Chrome 131 User-Agent string; Chromium launch now uses
  Playwright's default sandbox setting, matching the reference scraper.
- The old 500 browser-request cap and diagnostic runner's 550-check cap are
  removed. HTTP request counts remain observational; the 24-hour capture
  start budget and 720-second worker deadline remain enforced.
- The browser polls frames every five seconds for the reference's EASE marker
  and over 500 visible body characters. Live QuikStrike meeting links are
  discovered dynamically rather than accepting a fixed list of eight targets.
  Tab clicks are performed through DOM click with a 30-second deadline,
  loading indicators and actual displayed meeting dates checked afterward.
- Tables are located by their visible whitespace/case-tolerant
  `Target Rate (bps)` heading without requiring a separate Probability heading,
  not an exact multilevel CSS class list. There is a conservative displayed
  text fallback. English, Chinese and numeric meeting dates are accepted.
  Comparison columns and contract/mid-price metadata are retained when
  displayed and nonambiguous, but the backend candidate schema remains
  backward-compatible with the strict NOW distribution.
- The opt-in live diagnostic writes locally under the Git-ignored cache
  (or --output-dir) the tracker-compatible daily/YYYY-MM-DD.json and
  fedwatch_history.csv. Same-day rows are replaced, not duplicated.
  These exports are NOT a new production feed, an automatic upload, or a
  replacement for the already integrated reviewed PostgreSQL broker path.
