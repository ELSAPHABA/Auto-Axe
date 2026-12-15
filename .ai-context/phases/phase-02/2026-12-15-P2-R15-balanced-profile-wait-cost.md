# Phase 02 — R15 fixed-work monitored stage profile and driver wait-cost isolation (2026-12-15 KST)

## Entry, scope and independent review
- User continuation/max2 subagents. Entry clean `a3b3c9f3f87ca5211819de07497bb9e9b0fb111a`, origin `ed0f1ed0c9e2ccef35efa0ec86c41587b89683c0`, ahead18. Reused worker3 read-only design review, no new worker/no concurrent workload. Reviewed previous failed monitored ABBA, existing StageProfile and actual BffPool; advised fixed-count diagnostic separate from uninstrumented acceptance, correlated slow-tail vectors, low-frequency resource samples and protected driver comparison. No production code, host configuration, secret, provider, image or deployment changes. AdGuard Running/W32Time Stopped, existing16 containers preserved. Prior auth blocker and all operational gates retained.
- Read-only precheck: Windows logical CPUs8/physical memory21300563968B, Docker CPUs8/memory10345271296B, WSL loadavg0.05/0.50/0.53, free memory8302MiB/available8753MiB, swap0 used of3072MiB; WSL `/proc/pressure/{cpu,memory,io}` absent. Windows memory/CPU query did not return usable per-sample values in combined output. Not a continuous Windows host or PostgreSQL-specific resource measurement. Previous point-in-time NTP evidence retained; current in-run independent relative-clock guard used, no new independent absolute UTC certification.

## Test-only implementation and measurement contract
- `r15_linux_pool_benchmark.py`: distinct opt-in `--balanced-profile` D/P/P/D, official max4/min1/queue8/acquire2, fresh PG17 each arm, same seed1260/8 SSE/8 REST/3 writers. Fixed 30 REST pairs/client and24 writes/series, same minimum 2s/2.5s cycle intervals relative to actual start, no catch-up bursts/retry; actual elapsed may exceed60s, record cycle duration and start lateness relative to coroutine-local nominal slots. No change to `--balanced` fixed-duration acceptance or security/timeouts/guard/reset/authority. Existing independent clock guard wraps each arm, host requires matching functional/clock reports and additionally exact240+240 REST/72 commits/15 absent rollbacks/576 SSE/heads444/8 permits/DB0, profile counts, zero measured errors/cap omissions, >=45 resource samples, no timed pool errors/bad returns. Legacy profile remains separate; enhanced mode adds nested wait instrumentation and thread CPU, five slowest correlated handler vectors per lane. Count summaries reuse existing `p50_ms/p95_ms` field names for the explicitly named `nested_driver_wait_count` metric; interpret those values as counts, not milliseconds. No extra SQL in existing PG sampler; resource sampler at ~1s, cap180 samples, /proc/stat VM-wide CPU, /proc/meminfo, runner process CPU, optional runner cgroup cpu.stat and grouped PG activity occupancy. No PG-specific cgroup/CPU measurement, no Windows timed CPU capture or standalone event-loop-lag probe; ASGI dispatch/thread start and coroutine lateness are proxies. Optional cgroup stats absent in all four arms, no assumption of no throttling. Sampled PG wait-state occupancy not exact wait durations or CPU. Original StageProfile's per-op locks/role lookups and added hooks perturb workload; nested driver wait is not additive and no summation of unrelated p95s. SSE polling/heartbeat counts vary naturally; equal committed/REST work is not identical SQL poll count. Fixed-count profiling is diagnosis, NOT a replacement for prior fixed-duration acceptance.
- `r15_linux_wait_cost.py`: separate opt-in warm single disposable PG connection, pinned psycopg3.3.9 binary, same session/SELECT1/prepare=False/autocommit, statement timeout1s, A=base Connection.wait explicitly6s, B=actual _PoolConnection.wait6s. Only bound instance method substituted in test; both protected, any failure closes and aborts; no production bypass. 100 warmup queries, ABBA BAAB eight blocks200 each (800/variant). Synthetic immediately-ready local socket pair eight blocks2000 each (8000/variant), A=wait(timeout=None), B=wait(timeout=6s), preload byte each time, only synthetic uses uncapped native wait, outer host90s containment. Measures wall/thread CPU including operation instrumentation, not exact isolated CPU instruction overhead. Real query samples include transport/DB; no fault/contended workload comparison, not statistical causal proof or hard upper bound.
- First Ruff E501 resource scope line fixed; new profile gate/vector/resource tests and existing suite session49171 exit0 **94 passed/1 deselected/1 existing testcontainers deprecation warning in5.37s**; Ruff format/check of benchmark/profile/tests/wait probe and diff check pass. No full test suite/hosted CI claimed. Source runtime hash unchanged `8eb1e2ea4e094fd0b8df2d002e0ed152ab04dc20c6207ad111a5478c53a0eb04`.

## Actual fixed-work monitored ABBA
- Session98200 whole host `PROFILE_EXIT=0`; pinned runner28f003ca4960..., PG17 digest87c8b42f..., verified wheel3.3.4 SHA256be97c68ac0bf7c9eb95cd9640a5844e0eff3c5151df8805894d8873f30a8cecd, driver3.3.9 asserted. Owned internal network `r15-pool-206a83dab5-net`, no published ports/socket/pulls. Safe complete JSONL `apps/backend/.venv/r15-pool-fixture/balanced-profile-20261215-1730.jsonl`114327B SHA256 `7301cea11bd5aa29e065613190fea32029aacf88317ecc9ea53ad61c1a36098e`, created17:28:22/last write17:35:47 KST. Source SHA256 bench `e66a6a9863909f03baa66953e11b82f69d373d4bfbd52013eaf2812d77b74c3f`, profile `7d2e7c354bf814d35107f312e301ec298b8c0cabe1e6a9071a3403597a7af531`, tests `e50a90330af052843c2d0f997870613cc129ee474a31dc4c9bde5a73fb917f12`. No source changes during these measurements. Independently re-read all4 ordered start/result/clock/exit records, exact counts, no fault, no profile errors or omitted samples, actual cleanup. Each72 commits (24/series)/15 absent rollback/heads444/576 exact SSE, role/CONNECT revoke503+terminal EOF+restore200/revoked401, auto close8 permits/DB0. Expected post-probe connection errors distinct from normal load. No hosted CI or rebuilt image.

| Metric | Direct1 | Pool2 | Pool3 | Direct4 |
|---|---:|---:|---:|---:|
| Seed seconds | 10.742 | 11.215 | 9.667 | 12.859 |
| Fixed-work elapsed seconds | 60.464549 | 60.448728 | 60.476447 | 60.688652 |
| REST n/rate per sec | 480/7.938536 | 480/7.940614 | 480/7.936974 | 480/7.909222 |
| Physical attempts/connections incl writer | 1512 | 80 | 80 | 1500 |
| BFF-only | 1440 | 8 | 8 | 1428 |
| Snapshot p50/p95/max ms | 240.482/547.286/623.744 | 163.014/536.809/822.685 | 165.161/510.576/920.564 | 178.573/637.241/1415.598 |
| History p50/p95/max ms | 236.081/504.258/764.105 | 157.103/419.641/646.220 | 166.457/588.761/841.672 | 180.549/710.204/1314.071 |
| Writer nonrollback p95 ms | 445.422 | 375.819 | 432.422 | 405.167 |
| Writer rollback p95 ms | 442.147 | 439.119 | 584.991 | 1091.174 |
| REST/writer start lateness p95 ms | 326.971/255.809 | 290.461/122.443 | 353.623/177.564 | 584.396/95.586 |
| SSE poll handlers/heartbeats total | 232/232 | 240/240 | 236/236 | 226/226 |
| Sampled DB peak | 11 | 11 | 11 | 11 |
| Clock checks/max step ms | 1031/0.013 | 1035/0.068 | 1005/0.020 | 1041/0.028 |
| Max RAW gap seconds | 0.181038 | 0.168264 | 0.206602 | 0.290766 |
| Max abs mono rate error % | 0.000043 | 0.000007 | 0.000011 | 0.000026 |
| RAW workload seconds | 60.475035 | 60.459570 | 60.486889 | 60.699126 |
| Resource samples/span seconds | 61/62.555 | 61/62.043 | 61/62.172 | 61/62.247 |
| VM CPU busy % | 18.497 | 8.586 | 9.044 | 18.891 |
| VM I/O wait % | 0.557 | 0.591 | 0.536 | 0.667 |
| Runner average CPU cores | 0.778 | 0.441 | 0.462 | 0.779 |
| Min VM available memory KiB | 8706780 | 8690348 | 8689524 | 8701992 |
| Sampled PG active mean occupancy | 0.492 | 0.213 | 0.246 | 0.344 |
| Sampled PG total role mean occupancy | 1.213 | 8.049 | 8.082 | 1.066 |

- Forward D1→P2 connection reduction94.709%, p95 Snapshot−1.914%, History−16.780%, throughput+0.026%; reverse D4→P3 reduction94.667%, p95−19.877%/−17.100%, throughput+0.351%. Numeric gates met in this fixed-work profiled diagnostic only; earlier uninstrumented performance failure retained. Totals1920 REST/288 commits/60 absent rollback/2304 exact SSE/4112 clock samples/max step0.068ms. All relative pass, absolute false. VM average non-idle/non-iowait CPU lower by53.58/52.13%, runner average CPU cores lower43.28/40.66% in these pairs; 8 logical VM CPU, aggregate CPU low, memory available>8GiB, swap free unchanged3145728KiB, steal0. No sustained aggregate CPU/memory saturation evidenced here; transient scheduling/PG locks/host contention not excluded; no causal attribution to host or prior failed run. I/O wait0.54–0.67% and low sampled active/lock/IO occupancy are not time-weighted server waits. Pool retains more idle sessions despite lower churn; peak equal. Queue totals identity/market P2 34/60 of729,1471/3010ms, P3 35/72 of725,1294/3007ms; previous adverse market4533/3919ms. No normal workload connections_errors/returns_bad. No claim of throughput saturation or SLA.

## Stage evidence — exclusive per-handler sum p95 (ms)

| Lane / stage | Direct1 | Pool2 | Pool3 | Direct4 |
|---|---:|---:|---:|---:|
| Snapshot wall | 331.961 | 322.882 | 334.558 | 395.351 |
| connect | 112.475 | 0 | 0 | 130.932 |
| checkout | 0 | 95.869 | 67.261 | 0 |
| guard | 0 | 75.807 | 73.115 | 0 |
| sql | 197.850 | 135.434 | 128.326 | 260.010 |
| commit | 45.923 | 26.386 | 31.924 | 40.145 |
| reset | 0 | 32.018 | 33.348 | 0 |
| thread CPU | 83.494 | 40.286 | 41.989 | 87.234 |
| submit-to-start | 20.945 | 18.307 | 17.116 | 16.689 |
| History wall | 304.796 | 232.605 | 356.208 | 339.900 |
| connect | 119.481 | 0 | 0 | 112.302 |
| checkout | 0 | 4.226 | 46.477 | 0 |
| guard | 0 | 67.444 | 105.923 | 0 |
| sql | 140.855 | 83.010 | 117.273 | 162.097 |
| commit | 47.712 | 30.015 | 32.967 | 51.410 |
| reset | 0 | 34.951 | 35.733 | 0 |
| thread CPU | 97.611 | 43.916 | 59.870 | 102.893 |
| submit-to-start | 32.210 | 20.112 | 25.798 | 26.922 |
| SSE poll wall | 290.373 | 166.458 | 302.102 | 402.075 |
| Writer wall | 443.887 | 375.924 | 465.519 | 563.590 |
| Writer sql | 371.714 | 305.008 | 374.252 | 519.178 |

- Same-request correlated vectors show multiple tail mechanisms: P2 slowest History wall485.421ms, checkout269.945 (55.6%), guard89.337, SQL73.325, commit11.672, reset27.486, return0.068, residual13.589. P2 slowest Snapshot wall439.607 checkout200.760 (45.7%), guard72.342, SQL127.247, commit14.722, reset20.681. P3 slowest History wall493.619ms but checkout0.115ms, guard155.896, SQL151.281, commit111.571, reset52.303, return0.146, residual22.308. P3 slowest SSE poll wall567.767ms, checkout0.111, guard142.402, SQL244.283, commit126.270, reset50.171. Direct4 slowest Snapshot wall857.085, connect188.683, SQL407.882, commit255.117. Pool Snapshot/SSE wait count p95=38, History33, nested wait wall includes real DB/transport, not wrapper cost; not additive to exclusive stages. Checkout is getconn wall (not pure queue); large checkout in P2 is directly observed bottleneck on these requests but P3 example rules out queue as universal explanation. Guard/reset measurable cost; no causal counterfactual yet. Do not add stage quantiles; vectors for actual slowest handlers only, not necessarily slowest HTTP round-trip. Direct Writer SQL/client wall variation corroborates non-pool variation. Thread CPU lower in pool handlers, scheduling and SQL wall vary. No evidence justify weakening guard or reset.

## Controlled driver wait cost — actual separate sequential run
- Session30229 `WAIT_EXIT=0`, network `r15-pool-wait-cost-88756edf69-net`, PG17/pinned Linux/locked wheel and actual psycopg3.3.9 binary wait_c, same runtime, source hash `6d3a6629a5686679ac9f943199fcd3ea0007a24ef6bf3bbdc0a6679a78758d39`. Safe JSONL `apps/backend/.venv/r15-pool-fixture/wait-cost-20261215-1740.jsonl`4788B SHA256 `9054bb284076c366a2d16db7faac58fb12d08d15a2b90ee8405e1fdba56dc0e8`, created17:36:05/last write17:36:15 KST. Verified16 block records, two aggregates, one final pass, order A/B/B/A/B/A/A/B per test and counts. Both real variants cap6s; no production change. Synthetic A uncapped native on preloaded local socket only. Microdiagnostic does not use the independent 60s clock monitor; short monotonic/thread CPU measurements, not operating SLA.

| Metric (microseconds/op) | A | B |
|---|---:|---:|
| Real SQL n | 800 | 800 |
| Real wall p50/p95/mean | 155.699/437.299/231.290 | 160.499/430.100/240.017 |
| Real thread CPU p50/p95/mean | 95.3/224.1/137.439625 | 96.2/262.2/137.358875 |
| Synthetic n | 8000 | 8000 |
| Synthetic wall p50/p95/mean | 4.1/8.3/5.957116 | 4.6/8.5/6.248491 |
| Synthetic thread CPU p50/p95/mean | 3.4/7.0/4.8884 | 3.9/7.4/5.38605 |

- Real wrapper compared to equally capped base: median wall +4.800us, mean +8.727us, p95 −7.199us, mean CPU −0.08075us, block variation substantial. Synthetic deadline median wall/thread CPU +0.5us each, mean CPU+0.49765us. These tests do not support large intrinsic wrapper overhead as explanation of earlier hundreds-of-ms tail regression; not proof of zero overhead or all workloads. Illustrative 38 waits ×8.727us≈0.332ms is scale estimate under microbench assumption, not measured cumulative request overhead; actual nested wait includes real DB/network work. Retain 6s cap, no production timeout disablement or change.

## Decision, reproduction, cleanup
- **Profiled diagnostic passes; formal post-change uninstrumented performance acceptance still NOT MET**. Scope next: test-only controlled fixed `SET LOCAL statement_timeout='1s'; SET LOCAL lock_timeout='1s'` simple-query batching candidate, only if actual PG confirms both per-statement settings, failure/rollback and deadline behavior; compare stages/queue/guard with preserved security and reset, decide evidence before production patch. Consider controlled min=max4/warm-pool or cadence/host resource investigation only after evidence; no larger pool, blanket guard/reset removal or timeout weakening. Then uninstrumented monitored equal-work acceptance under same historical thresholds, longer max4 load, remaining actual faults/native PG, actual rebuilt image/CI/security/UTC/real operating gates. No production optimization implemented in this turn. R15 formal OPEN, Phase2 VALIDATION_PENDING, default direct/max4 experimental/operating NO-GO. Historical failures and positive runs all retained.
- Reproduce from root using process-scoped `AUTOAXE_R15_LINUX_POOL=1` and `apps/backend/.venv/Scripts/python.exe apps/backend/tests/r15_linux_pool_benchmark.py --balanced-profile`; separate `AUTOAXE_R15_WAIT_COST=1` and `.../r15_linux_wait_cost.py` after first completes. Remove flags in finally; pinned local fixtures only, no provider/production data. Require entire exit0 and indexed matching reports, exact realized counts and actual fixture disposal; no selective retry to green. End original16 containers/two running, no owned r15 containers/network/dangling images. AdGuard Running/W32Time Stopped unchanged. Diff check pass; publication separately recorded.

## Publication
- Local test/docs commit `e9aa665` saves all ten intended files; staged diff and Ruff format/check pass. Ordinary noninteractive push56878 exited128 (`Cannot prompt because user interactivity has been disabled`, `could not read Username for 'https://github.com'`). No force/alternate push, credential mutation or new hosted CI; all prior pending commits retained. Recheck actual local/remote heads and restore authorized Git authentication before normal publication.
