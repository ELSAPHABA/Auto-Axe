# CME FedWatch — 미국 금리 인상 확률

Session 29, 2026-11-28. User-selected source: [CME FedWatch Korean page](https://www.cmegroup.com/ko/markets/interest-rates/cme-fedwatch-tool.html), **Target Rate - Probabilities**.

## Implementation

### Session 51 — authenticated HTTPS edge integration

The Session50 operational Compose smoke now also supports actual Keycloak/Caddy with an ephemeral trusted CA, a real OIDC PKCE login and a new authenticated session, no seeded session. The combined `--oidc --fedwatch` run passed both reviewed synthetic source reads through the real HTTPS edge before/after service restart, HTTPS SSE reconnection and revocation. Actual provider access stays disabled. Disposable Keycloak dev mode and the isolated CA are not production identity infrastructure. [Session 51](../../.ai-context/phases/phase-02/2026-11-29-51.md).

### Session 50 — operational Compose integration

The actual operational Compose profiles were exercised using disposable PG17, isolated internal networks, ephemeral mTLS certificates, running broker/schedulers and one-shot containers from both actual worker images. Both inactive sources were rejected first. Explicit offline fixture execution then verified 429 and Retry-After, archive promotion, eight-meeting Chromium recovery, both receipt and authenticated Web proxy reads, service restart and SSE reconnection/revocation. The production egress flags remained zero and the live DOM example disabled. Windows temporary-directory ACL prevented the first broker mount; only ephemeral fixture TLS material was moved to an ignored Docker-readable host mount directory, removed at cleanup. Run `scripts/phase2_core_smoke.py --fedwatch` using the backend environment. Actual provider calls, live OIDC/HTTPS edge, production data persistence and soak are distinct unverified acceptance items. [Session 50](../../.ai-context/phases/phase-02/2026-11-29-50.md).

### Session 48 — local failure and recovery across both real workers


### Session 47 — local end-to-end development verification


### Session 46 — stopped scheduler detection


### Session 45 — observed selector draft and operational acceptance


### Session 44 — v6 native initial redirect candidate


### Session 43 — durable fallback recovery and broker verification


### Session 42 — observed Current view and v5 candidate


### Session 41 — real archive compatibility validation (2026-11-29)


### Session 40 — meeting-by-meeting capture and GitHub archive fallback

User selected [cme-fedwatch-tracker](https://github.com/zuowood1234/cme-fedwatch-tracker) as a reference and fallback. Its Chinese-page collector iterates visible meeting tabs and parses per-meeting target-rate probabilities. Auto-Axe independently implements that workflow for the existing reviewed Korean-page source; it does not vendor the reference scraper or its market data.

- Reviewed manifest v4: existing common fields, `frame_url`, `render_mode: "dynamic"`, `futures_price_header: null`, `meeting_date_format`, `session_path: "/User/QuikStrikeView.aspx"`, exact ordered `meeting_targets` (1–24 distinct ASP.NET postback targets), `current_probability_header`, and selectors `iframe/root/table/meeting_tabs/meeting_date`. No `postback_target` in v4. Selectors, visible labels, target list and session flow must be independently verified; there is no production-ready live manifest. v1–v3 remain supported. All meetings must be captured with a matching displayed date, current target, aligned contiguous probability bands and valid totals. Repeated targets, unexpected navigation and stale/partial results fail the whole capture.
- The owner-only dashboard uses the primary reviewed observation or a labeled archive fallback, does not replace a newer direct observation with older archive data, and returns to the primary once a newer/equivalent healthy observation is available. Shows original archive date, format and link; older-than-seven-day data is historical, not the current scalar.

- `cme_fedwatch`, `US_FED_RATE_PROBABILITY`, percent, snapshot, migration `0026_fedwatch`. Separate source from CME expiration calendar. One snapshot stores the current target lower/upper bps and the displayed complete meeting/date/range probability distributions as metadata. Scalar is next displayed FOMC hike probability (sum of higher target ranges); derive cut/hold/hike using the current range. Later meetings are marginal probabilities relative to the current range, not probabilities of a hike at that particular meeting. No inferred meeting dates, timestamps, missing probabilities or normalization.
- Session 30 verification supersedes the Session 29 transport choice. The Korean landing page's public iframe link, opened through a web reader, redirected to QuikStrike Error with an unexpected null referrer access-denial message. No market probabilities were received, and no repeated direct request, fabricated referrer or access-control bypass was attempted. Direct iframe FetcherSession acquisition is removed; Scrapling Selector remains for offline parsing. Browser only permits HTTPS GET to the two public page hosts, exact top/frame navigation, no redirect, no retry, no WS, no stealth, bounded requests/body/worker time. Browser response-size checks occur after route.fetch; external network enforcement remains mandatory.
- The official guide distinguishes default Current and Probabilities views, and documents that the latter also lists futures prices. A reviewed, unique visible Probabilities tab must be selected. The table parser accepts ISO dates or explicitly reviewed English day/month/year dates, one exact independently reviewed futures-price column (ignored, not stored), basis point range labels, percent cells, exact title/header, ascending unique rows, aligned contiguous 25bp bands and rounding tolerance (max 0.5 percentage points). Actual UI click, live selectors, date/rate labels, current target, completeness, and required network methods remain unverified; do not assume the synthetic layout matches the provider.
- Compose opt-in `fedwatch` scheduler/worker, separate egress, shared private broker.






