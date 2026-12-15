import { lazy, Suspense, useEffect, useId, useMemo, useState } from "react";
import {
  useInfiniteQuery,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { Link, useParams } from "react-router";
import {
  getApprovedMarketSeries,
  getDashboardPage,
  getHealth,
  getOfficialEvents,
  getPagedMarketSeries,
  hasAuthorizedSession,
  historyQualities,
  type ApprovedMarketPage,
  type AuthorizedSnapshot,
  type HistoryQuality,
  type IndicatorView,
  type PagedMarketPage,
} from "./api";
import { useAuthorizedSession, useAuthorizedSnapshot } from "./authorized-live";
import { SnapshotGate, type Delta, type LiveStatus } from "./live";
import {
  BinanceOptionsPanel,
  CorporateGuidancePanel,
  ExpiryCalendarPanel,
  SeibroPanel,
} from "./reviewed-panels";
import { useUi, type RatioKind } from "./store";
import { selectVix } from "./vix-selection";
import { MANUAL_LABELS, ManualReferencePanel } from "./manual-reference";
import {
  filterIndicatorCatalog,
  getCompleteIndicatorCatalog,
  type CatalogOrder,
} from "./indicator-catalog";

const FixtureChart = lazy(() =>
  import("./fixture-chart").then((item) => ({ default: item.FixtureChart })),
);
const ApprovedChart = lazy(() =>
  import("./approved-chart").then((module) => ({
    default: module.ApprovedChart,
  })),
);
const OfficialHistory = lazy(() =>
  import("./approved-chart").then((module) => ({
    default: module.OfficialHistory,
  })),
);
const CnnPanel = lazy(() =>
  import("./cnn-panel").then((module) => ({ default: module.CnnPanel })),
);

const CATEGORIES = [
  { id: "market", title: "시장", description: "가격·변동성·선물" },
  { id: "equities", title: "주식 / ETF", description: "재무·거래량·기술지표" },
  { id: "macro", title: "경제 지표", description: "경기·물가·고용" },
  { id: "rates", title: "기준금리", description: "중앙은행 정책" },
  { id: "calendar", title: "일정 / 공시", description: "발표·만기·가이던스" },
  { id: "sentiment", title: "심리", description: "Fear & Greed · DOUGHCON" },
  { id: "industry", title: "산업", description: "DRAM · 해외주식 결제" },
  { id: "manual", title: "수동 입력", description: "허용된 수동 관측" },
] as const;

const RATIO_LABELS: Record<RatioKind, string> = {
  global_accounts: "전체 계정",
  top_accounts: "상위 계정",
  top_positions: "상위 포지션",
  taker_volume: "Taker 매수·매도 거래량",
};

const RATIO_PRODUCTS: Readonly<Record<string, string>> = {
  BITCOIN_BINANCE_SPOT: "BTCUSDT",
  BTCUSDT_BINANCE_SPOT_1M_CLOSE: "BTCUSDT",
  GOLD_BINANCE_PERP: "XAUUSDT",
  SILVER_BINANCE_PERP: "XAGUSDT",
  COPPER_BINANCE_PERP: "COPPERUSDT",
  WTI_BINANCE_PERP: "CLUSDT",
  WTI_BINANCE_PERP_SNAPSHOT: "CLUSDT",
  BRENT_BINANCE_PERP: "BZUSDT",
  BRENT_BINANCE_PERP_SNAPSHOT: "BZUSDT",
};

const RATIO_DESCRIPTIONS: Record<RatioKind, string> = {
  global_accounts: "전체 계정 수 기준 롱·숏 비중",
  top_accounts: "상위 트레이더 계정 수 기준 롱·숏 비중",
  top_positions: "상위 트레이더 포지션 규모 기준 롱·숏 비중",
  taker_volume: "Taker 매수·매도 거래량이며 보유 포지션 비율이 아닙니다.",
};

const RATIO_KST = new Intl.DateTimeFormat("ko-KR", {
  timeZone: "Asia/Seoul",
  dateStyle: "short",
  timeStyle: "medium",
  hour12: false,
});

// Oil logical cards may switch to a different provider's contract. Never
// attach Binance statistics to a Yahoo fallback or absent active selection.
function ratioProduct(
  id: string,
  snapshot?: AuthorizedSnapshot,
): string | undefined {
  if (id === "WTI_BINANCE_PERP" || id === "BRENT_BINANCE_PERP") {
    const active = snapshot?.meta.oil_selected?.[id];
    if (active !== id && active !== `${id}_SNAPSHOT`) return undefined;
  }
  return RATIO_PRODUCTS[id];
}

export function RatioBar({
  symbol,
  kind,
  snapshot,
  unsupported,
}: {
  symbol?: string;
  kind: RatioKind;
  snapshot?: AuthorizedSnapshot;
  unsupported?: string;
}) {
  const point = symbol
    ? snapshot?.data.find(
        (p) =>
          p.series_id === `BINANCE_${kind.toUpperCase()}_${symbol}` &&
          p.source_id === "binance_futures" &&
          p.unit === "ratio",
      )
    : undefined;
  const ratio =
    point?.value != null && /^\d+(?:\.\d+)?$/.test(point.value)
      ? Number(point.value)
      : NaN;
  const sourceTime = point?.source_event_at
    ? Date.parse(point.source_event_at)
    : NaN;
  const valid =
    point?.quality === "valid" &&
    Number.isFinite(ratio) &&
    ratio >= 0 &&
    Number.isFinite(sourceTime);
  const percent = valid ? (ratio / (1 + ratio)) * 100 : 0;
  const tenths = Math.round(percent * 10);
  const left = kind === "taker_volume" ? "BUY" : "LONG";
  const right = kind === "taker_volume" ? "SELL" : "SHORT";
  const status = !symbol
    ? (unsupported ?? "미지원 종목")
    : !point
      ? "확인된 비율 없음"
      : !valid
        ? `확인된 비율 없음 · ${point.quality}`
        : null;
  return (
    <div className="product-ratio" aria-label={RATIO_LABELS[kind]}>
      <div className="ratio-caption">
        <strong>{RATIO_LABELS[kind]}</strong>
        {symbol && <span>Binance {symbol} Futures · 5분 집계</span>}
      </div>
      <div
        className={`ratio-track${valid ? " ratio-track-valid" : ""}`}
        aria-hidden="true"
      >
        {valid && (
          <span className="ratio-fill" style={{ width: `${percent}%` }} />
        )}
      </div>
      <div className="ratio-footer">
        <span>
          {left} {valid ? `${(tenths / 10).toFixed(1)}%` : "—"}
        </span>
        <span>
          {right} {valid ? `${((1000 - tenths) / 10).toFixed(1)}%` : "—"}
        </span>
      </div>
      <p className="ratio-status" title={point?.source_event_at ?? undefined}>
        {status ?? "valid"}
        {Number.isFinite(sourceTime) &&
          ` · ${RATIO_KST.format(sourceTime)} KST`}
      </p>
    </div>
  );
}

function RatioSwitch({
  checked,
  onToggle,
  label,
}: {
  checked: boolean;
  onToggle: () => void;
  label: string;
}) {
  return (
    <button
      type="button"
      className="ratio-switch"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      onClick={onToggle}
    >
      <span className="ratio-switch-track" aria-hidden="true" />
      {label} {checked ? "ON" : "OFF"}
    </button>
  );
}

export function ProductRatioPanel({ instrumentId }: { instrumentId: string }) {
  const snapshot = useAuthorizedSnapshot();
  const [expanded, setExpanded] = useState(false);
  const symbol = ratioProduct(instrumentId, snapshot);
  return (
    <section className="panel" aria-label="상품별 롱숏 비율">
      <div className="panel-header">
        <div>
          <h2>상품별 롱·숏 비율</h2>
          <p className="subline">
            {symbol
              ? `Binance ${symbol} Futures · 5분 집계`
              : "현재 상품의 승인된 비율 참조 없음"}
          </p>
          {symbol === "BTCUSDT" && (
            <p className="subline">현물 가격과 별도의 선물 통계</p>
          )}
        </div>
        <RatioSwitch
          checked={expanded}
          onToggle={() => setExpanded((old) => !old)}
          label="상세 비율"
        />
      </div>
      {expanded &&
        (symbol ? (
          <>
            <div className="ratio-grid">
              {(
                ["global_accounts", "top_accounts", "top_positions"] as const
              ).map((kind) => (
                <div className="ratio-card" key={kind}>
                  <RatioBar symbol={symbol} kind={kind} snapshot={snapshot} />
                  <p className="ratio-status">{RATIO_DESCRIPTIONS[kind]}</p>
                </div>
              ))}
            </div>
            <div className="ratio-card ratio-taker">
              <RatioBar
                symbol={symbol}
                kind="taker_volume"
                snapshot={snapshot}
              />
              <p className="ratio-status">{RATIO_DESCRIPTIONS.taker_volume}</p>
            </div>
          </>
        ) : (
          <p className="panel-empty">미지원 종목 또는 활성 Binance 계약 없음</p>
        ))}
    </section>
  );
}

function useDashboard(category?: string, enabled = true) {
  return useInfiniteQuery({
    queryKey: ["dashboard", "fixture", category ?? "all"],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      getDashboardPage({ category, cursor: pageParam, signal }),
    enabled,
    getNextPageParam: (last) => last.meta.next_cursor,
    retry: false,
    staleTime: 10_000,
  });
}

function useFixtureStream(): LiveStatus {
  const [status, setStatus] = useState<LiveStatus>("connecting");
  const query = useQueryClient();
  useEffect(() => {
    let disposed = false;
    let generation = 0;
    let ready = false;
    const refresh = () => {
      void query.invalidateQueries({ queryKey: ["dashboard"] });
    };
    // During SSE outage, GET remains the authoritative fallback, not cached SSE values.
    const fallback = window.setInterval(() => {
      if (!ready && !disposed) refresh();
    }, 15_000);
    const gate = new SnapshotGate(refresh);
    const synchronize = async () => {
      const myGeneration = ++generation;
      ready = false;
      setStatus("reconnecting");
      gate.reconnect();
      try {
        const snapshot = await getDashboardPage();
        if (disposed || myGeneration !== generation) return;
        gate.snapshot({ dashboard: snapshot.meta.version });
        ready = true;
        setStatus("ready");
      } catch {
        if (!disposed && myGeneration === generation) {
          ready = false;
          setStatus("stale");
        }
      }
    };
    let stream: EventSource;
    try {
      stream = new EventSource("/api/v1/dashboard/stream", {
        withCredentials: true,
      });
    } catch {
      setStatus("stale");
      return () => window.clearInterval(fallback);
    }
    stream.addEventListener("ready", () => {
      void synchronize();
    });
    stream.addEventListener("market.invalidate", (event) => {
      try {
        gate.receive(JSON.parse((event as MessageEvent<string>).data) as Delta);
        if (!disposed) void synchronize();
      } catch {
        gate.reconnect();
        setStatus("stale");
      }
    });
    stream.onerror = () => {
      generation += 1;
      ready = false;
      setStatus("reconnecting");
      gate.reconnect();
    };
    return () => {
      disposed = true;
      generation += 1;
      window.clearInterval(fallback);
      stream.close();
    };
  }, [query]);
  return status;
}

function DataStatus({ row }: { row: IndicatorView }) {
  const fixture = row.quality === "synthetic_fixture";
  return (
    <span className={"data-status " + (fixture ? "data-status-fixture" : "")}>
      <span aria-hidden="true" className="status-dot" />
      {fixture ? "합성 데이터" : "수집 권한 미확인"}
    </span>
  );
}

// Typed ledgers are not scalar market series. Keep their status and value
// authority in the existing authenticated panels rather than fake quotes.
const TYPED_INDICATORS: Readonly<Record<string, string>> = {
  BINANCE_OPTIONS_EXPIRATION: "binance-options",
  CME_INDEX_EXPIRATION: "expiry",
  US_CORPORATE_GUIDANCE: "guidance",
  US_ECONOMIC_CALENDAR: "official-events",
  US_OPTIONS_EXPIRATION: "expiry",
  US_SINGLE_STOCK_FUTURE_EXPIRATION: "expiry",
  US_WITCHING: "expiry",
  SEIBRO_TOP50_USD: "seibro",
  US_CPI: "official-events",
  US_GDP: "official-events",
  US_NONFARM_PAYROLL: "official-events",
  US_PCE: "official-events",
  US_RETAIL_SALES: "official-events",
  US_UNEMPLOYMENT: "official-events",
  BOE_BANK_RATE: "official-events",
  BOJ_EFFECTIVE_CALL_RATE: "official-events",
  BOJ_POLICY_TARGET: "official-events",
  ECB_DFR: "official-events",
  US_FED_TARGET_RANGE: "official-events",
  ...Object.fromEntries(
    Object.keys(MANUAL_LABELS).map((id) => [id, "manual-" + id]),
  ),
};

const YAHOO_TREASURY = new Set(["UST_3M", "UST_5Y", "UST_10Y", "UST_30Y"]);

function DoughconCard({ row }: { row: IndicatorView }) {
  const session = useQuery({
    queryKey: ["auth", "session"],
    queryFn: hasAuthorizedSession,
    retry: false,
    refetchInterval: 30_000,
  });
  const history = useQuery({
    queryKey: ["authorized", "history", row.indicator_id],
    queryFn: () => getApprovedMarketSeries(row.indicator_id),
    enabled: session.data === true && !session.isError,
    retry: false,
    refetchInterval: 30_000,
  });
  const point =
    session.data === true && !session.isError && !history.isError
      ? history.data?.data[0]
      : undefined;
  const level = point && /^[1-5]$/.test(point.value ?? "") ? point.value : null;
  const collectorStatus = history.data?.meta.collector_status;
  const checkedAt = history.data?.meta.collector_checked_at;
  const checkedRecently = checkedAt
    ? Date.parse(history.data?.meta.as_of ?? "") - Date.parse(checkedAt) <=
      660_000
    : false;
  const collecting =
    checkedRecently &&
    (collectorStatus === "healthy" || collectorStatus === "no_update");
  const statusText = level
    ? collecting
      ? "최근 저장값 · 참고용"
      : "이전 저장값 · 수집 상태 확인 필요"
    : "조회 가능한 데이터 없음";
  return (
    <article
      className="indicator-card"
      aria-label={row.label}
      data-indicator-id={row.indicator_id}
    >
      <div className="indicator-card-top">
        <span className="indicator-source">pizzint</span>
        <span className="data-status">{statusText}</span>
      </div>
      <h3>DOUGHCON</h3>
      <div className="indicator-value">{level ?? "—"}</div>
      <p className="indicator-note">
        {level && point?.source_event_at
          ? "API 시각 (UTC): " + point.source_event_at
          : "인증·데이터 제공 상태 확인 필요"}
      </p>
      <span className="indicator-frequency">
        5분 수집 · 금융 판단 및 자동 주문에 사용하지 않음
      </span>
    </article>
  );
}

export function IndicatorCard({
  row,
  expandRatio = false,
}: {
  row: IndicatorView;
  expandRatio?: boolean;
}) {
  const snapshot = useAuthorizedSnapshot();
  const { showRatios, ratioKind } = useUi();
  const vix =
    row.indicator_id === "VIX" ? selectVix(snapshot?.data) : undefined;
  const twoYear = row.indicator_id === "UST_2Y_TOSS";
  const storedSelection = twoYear
    ? (snapshot?.meta.two_year_selected ?? null)
    : snapshot?.meta.oil_selected?.[row.indicator_id];
  // Old snapshots may still carry a retired Yahoo oil WS selection.
  const selected = storedSelection?.endsWith("_YAHOO_FUTURES_WS")
    ? null
    : storedSelection;
  const sourceId = vix?.point
    ? vix.point.series_id
    : selected === undefined
      ? row.indicator_id
      : selected;
  const point = snapshot?.data.find((item) => item.series_id === sourceId);
  const oilName = row.indicator_id === "WTI_BINANCE_PERP" ? "WTI" : "Brent";
  const label = twoYear
    ? selected === "UST_2Y_TREASURY"
      ? "미국 국채 2년 (미 재무부 일별 fallback)"
      : "미국 국채 2년 (토스증권)"
    : selected?.endsWith("_YAHOO_FUTURES_HISTORY")
      ? `${oilName} (Yahoo 선물 History fallback)`
      : selected?.endsWith("_SNAPSHOT")
        ? `${oilName} (Binance WS)`
        : row.label;
  if (row.indicator_id === "PENTAGON_PIZZA_PIZZINT")
    return <DoughconCard row={row} />;
  if (row.indicator_id === "US_FED_RATE_PROBABILITY") return <FedWatchCard />;
  const typed = TYPED_INDICATORS[row.indicator_id];
  if (typed || row.cadence === "reference_only") {
    return (
      <article
        className="indicator-card"
        aria-label={row.label}
        data-indicator-id={row.indicator_id}
      >
        <div className="indicator-card-top">
          <span className="indicator-source">{row.source_id}</span>
          <span className="data-status">
            {typed ? "전용 데이터 조회" : "참고용 등록"}
          </span>
        </div>
        <h3>{row.label}</h3>
        <p className="indicator-note">{row.source_note || row.cadence}</p>
        {typed ? (
          <Link className="indicator-detail-link" to={"/data/" + typed}>
            전용 패널 조회
          </Link>
        ) : (
          <p className="indicator-note">운영 수집 미구현 · 데이터 없음</p>
        )}
      </article>
    );
  }
  return (
    <article
      className="indicator-card"
      aria-label={label}
      data-indicator-id={row.indicator_id}
    >
      <div className="indicator-card-top">
        <span className="indicator-source">
          {point?.source_id ?? row.source_id}
        </span>
        {selected === null ? (
          <span className="data-status">unavailable</span>
        ) : point ? (
          <span className="data-status">저장 관측 · {point.quality}</span>
        ) : (
          <DataStatus row={row} />
        )}
      </div>
      <h3 title={label}>{label}</h3>
      <div className="indicator-value">
        {selected === null
          ? "—"
          : point
            ? (point.value ?? "—")
            : (row.value ?? "—")}
        <span>
          {selected !== null && (point?.value != null || row.value !== null)
            ? (point?.unit ?? row.unit)
            : "데이터 없음"}
        </span>
      </div>
      <p className="indicator-note">
        {vix && point
          ? (vix.closed ? "시장 휴장 · " : "") +
            (sourceId === "VIX_YAHOO_HISTORY"
              ? "History Chart · 마지막 가격/종가 후보"
              : sourceId === "VIX_YAHOO_WS"
                ? "Yahoo WS · 2026-12-07 실측 약 15분 지연"
                : "Yahoo 기존 관측값") +
            " · 원본 시각 (UTC): " +
            (point.source_event_at ?? "—")
          : selected?.endsWith("_YAHOO_FUTURES_HISTORY") && point
            ? (point.collector_status === "session_closed"
                ? "시장 휴장 · "
                : "") +
              "Yahoo 선물 마지막 가격/종가 후보 · 정산가/계약월 미검증 · 원본 시각 (UTC): " +
              (point.source_event_at ?? "—")
            : twoYear && selected === "UST_2Y_TOSS"
              ? "수집 시각 (UTC): " + (point?.received_at ?? "—")
              : twoYear && selected === "UST_2Y_TREASURY"
                ? "미 재무부 공식 일별값 · 장중 실시간 아님"
                : twoYear && selected === null
                  ? "승인된 2년물 관측값 없음"
                  : row.indicator_id === "NASDAQ100_CME_NQ_YAHOO_DELAYED" &&
                      point
                    ? "Yahoo NQ=F 지연 비교 · 월물·롤 미검증 · 비거래 · 1분봉 기준 시각 (UTC): " +
                      (point.source_event_at ?? "—")
                    : YAHOO_TREASURY.has(row.indicator_id) && point
                      ? "Yahoo 1분봉 기준 시각 (UTC): " +
                        (point.source_event_at ?? "—") +
                        " · 지연 가능 · 확정/실시간 미검증"
                      : point?.source_event_at
                        ? "원본 시각 (UTC): " + point.source_event_at
                        : selected === null
                          ? "활성 원유 공급원 없음"
                          : row.source_note || row.cadence}
      </p>
      <span className="indicator-frequency">
        {twoYear && selected === "UST_2Y_TREASURY" ? "1d" : row.cadence}
      </span>
      {point?.collector_status && (
        <p className="indicator-note">수집 상태: {point.collector_status}</p>
      )}
      {expandRatio && showRatios && (
        <RatioBar
          symbol={ratioProduct(row.indicator_id, snapshot)}
          kind={ratioKind}
          snapshot={snapshot}
          unsupported={
            row.indicator_id === "WTI_BINANCE_PERP" ||
            row.indicator_id === "BRENT_BINANCE_PERP"
              ? "활성 Binance 계약 없음 · 다른 공급원 비율 미연결"
              : undefined
          }
        />
      )}
      {(row.category === "market" || point || row.category === "equities") && (
        <Link
          className="indicator-detail-link"
          to={"/market/" + encodeURIComponent(sourceId ?? row.indicator_id)}
        >
          원본·시계열 상세
        </Link>
      )}
    </article>
  );
}

export function FedWatchCard() {
  const session = useQuery({
    queryKey: ["auth", "session"],
    queryFn: hasAuthorizedSession,
    retry: false,
    refetchInterval: 30_000,
  });
  const history = useQuery({
    queryKey: ["authorized", "history", "US_FED_RATE_PROBABILITY"],
    queryFn: () => getApprovedMarketSeries("US_FED_RATE_PROBABILITY", 1),
    enabled: session.data === true && !session.isError,
    retry: false,
    refetchInterval: 30_000,
  });
  const archive = useQuery({
    queryKey: ["authorized", "history", "US_FED_RATE_PROBABILITY_ARCHIVE"],
    queryFn: () =>
      getApprovedMarketSeries("US_FED_RATE_PROBABILITY_ARCHIVE", 1),
    enabled: session.data === true && !session.isError,
    retry: false,
    refetchInterval: 30_000,
  });
  const [selected, setSelected] = useState("");
  const primary =
    session.data === true && !session.isError && !history.isError
      ? history.data?.data[0]
      : undefined;
  const fallback =
    session.data === true && !session.isError && !archive.isError
      ? archive.data?.data[0]
      : undefined;
  const archiveDay = fallback?.fedwatch?.snapshot_date;
  const captureDay = primary?.fedwatch?.captured_at?.slice(0, 10);
  // Legacy rows only establish a receipt upper bound, not a capture date.
  const receiptDay = primary?.received_at.slice(0, 10);
  const directDay = captureDay ?? receiptDay;
  const primaryFailed =
    history.isError ||
    ["unknown", "blocked", "schema_error"].includes(
      history.data?.meta.collector_status ?? "",
    ) ||
    history.data?.meta.collector_reason === "scrape_review_rejected";
  // Never let a delayed archive replace a newer official display snapshot.
  const useArchive = Boolean(
    archiveDay &&
    (!primary?.fedwatch ||
      (directDay &&
        (archiveDay > directDay ||
          (archiveDay === directDay && primaryFailed)))),
  );
  const point = useArchive ? fallback : primary;
  const distribution = point?.fedwatch;
  const meetings = distribution?.meetings ?? [];
  const meeting =
    meetings.find((m) => m.meeting_date === selected) ?? meetings[0];
  const asOf = (useArchive ? archive : history).data?.meta.as_of?.slice(0, 10);
  const expired = meeting && asOf && meeting.meeting_date < asOf;
  const archiveExpired = Boolean(
    useArchive &&
    archiveDay &&
    asOf &&
    Date.parse(asOf) - Date.parse(archiveDay) > 7 * 86_400_000,
  );
  const range = (low: number, high: number) =>
    `${(low / 100).toFixed(2)}–${(high / 100).toFixed(2)}%`;
  return (
    <article
      className="indicator-card"
      aria-label="미국 금리 인상 확률"
      data-indicator-id="US_FED_RATE_PROBABILITY"
    >
      <div className="indicator-card-top">
        <span className="indicator-source">
          {useArchive ? "FedWatch Tracker · GitHub fallback" : "CME FedWatch"}
        </span>
      </div>
      <h3>미국 금리 인상 확률</h3>
      {distribution && meeting ? (
        <>
          <label>
            FOMC 회의{" "}
            <select
              value={meeting.meeting_date}
              onChange={(e) => setSelected(e.target.value)}
            >
              {meetings.map((m) => (
                <option key={m.meeting_date}>{m.meeting_date}</option>
              ))}
            </select>
          </label>
          <p className="indicator-note">
            수집 당시 목표금리{" "}
            {range(
              distribution.current_lower_bp,
              distribution.current_upper_bp,
            )}
          </p>
          <div className="indicator-value">
            {expired || archiveExpired ? "—" : meeting.hike}
            <span>%</span>
          </div>
          {expired && <p role="status">지난 회의의 과거 검수 데이터입니다.</p>}
          {useArchive && (
            <p role="status">
              제3자 일별 아카이브 · 기준일 {archiveDay} ·{" "}
              {distribution.archive_format?.toUpperCase()}
              {archiveExpired ? " · 7일 초과 과거 데이터" : ""}
            </p>
          )}
          {!useArchive && primaryFailed && (
            <p role="status">직접 수집 실패 · 마지막 검수 데이터입니다.</p>
          )}
          {!useArchive && (
            <p className="indicator-note">
              직접 수집 완료 (UTC):{" "}
              {distribution.captured_at ?? "미확인 (기존 수신 기록만 존재)"}
              {" · 공급자 발표 시각 아님"}
              {!captureDay &&
                archiveDay &&
                " · 아카이브와 실제 수집일 순서 미확인"}
            </p>
          )}
          <p>
            인하 {meeting.cut}% · 동결 {meeting.hold}% · 인상 {meeting.hike}%
          </p>
          <table>
            <thead>
              <tr>
                <th>목표금리</th>
                <th>확률</th>
              </tr>
            </thead>
            <tbody>
              {meeting.probabilities.map((p) => (
                <tr key={p.lower_bp}>
                  <td>{range(p.lower_bp, p.upper_bp)}</td>
                  <td>{p.probability}%</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="indicator-note">
            {useArchive ? "아카이브 수신" : "브로커 수신"} 시각 (UTC):{" "}
            {point?.received_at} · 원본 갱신 시각 미확인. 재반입 시 실제 수집
            시각과 수신 시각이 다를 수 있습니다. 미래 회의는 현재 목표금리 대비
            확률이며 회의 자체의 인상 확률과 다릅니다.
          </p>
        </>
      ) : (
        <>
          <div className="indicator-value">—</div>
          <p className="indicator-note">
            수집 데이터가 없습니다. 수집 상태를 확인해 주세요.
          </p>
        </>
      )}
      <span className="indicator-frequency">
        직접 수집 최소 6시간 간격 · 24시간 최대 4회 시작
      </span>
      <a
        href="https://www.cmegroup.cn/fed-watch/"
        target="_blank"
        rel="noreferrer"
      >
        CME FedWatch 원본
      </a>
      {useArchive && (
        <a
          href={
            "https://github.com/zuowood1234/cme-fedwatch-tracker/blob/main/data/" +
            (distribution?.archive_format === "json"
              ? "daily/" + archiveDay + ".json"
              : "fedwatch_history.csv")
          }
          target="_blank"
          rel="noreferrer"
        >
          GitHub 아카이브 출처
        </a>
      )}
    </article>
  );
}

export function RatioPanel() {
  const { showRatios, ratioKind, toggleRatios, setRatioKind } = useUi();
  return (
    <div className="ratio-controls">
      <RatioSwitch
        checked={showRatios}
        onToggle={toggleRatios}
        label="글로벌 비율"
      />
      {showRatios && (
        <>
          <label>
            집계 기준
            <select
              aria-label="롱숏 집계 기준"
              value={ratioKind}
              onChange={(event) =>
                setRatioKind(event.target.value as RatioKind)
              }
            >
              {(Object.keys(RATIO_LABELS) as RatioKind[]).map((kind) => (
                <option key={kind} value={kind}>
                  {RATIO_LABELS[kind]}
                </option>
              ))}
            </select>
          </label>
          <p className="ratio-status">
            {RATIO_DESCRIPTIONS[ratioKind]} · BTC 현물 가격은 별도 Futures 통계
            참조
          </p>
        </>
      )}
    </div>
  );
}
function StreamBadge({ status }: { status: LiveStatus }) {
  return (
    <span className="stream-badge">
      <span className="status-dot" />
      {status === "ready"
        ? "Fixture 연결됨"
        : status === "reconnecting"
          ? "재연결 · 재동기화"
          : status === "stale"
            ? "연결 상태 미확인"
            : "연결 중"}
    </span>
  );
}

function SummaryStrip({ total }: { total: number }) {
  const market = useAuthorizedSnapshot();
  const stored =
    market?.data.filter((point) => point.value !== null).length ?? 0;
  return (
    <div className="summary-strip">
      <div>
        <span>등록 지표</span>
        <strong>{total || "—"}</strong>
        <small>자동 수집 보장 아님</small>
      </div>
      <div>
        <span>실제 시장 시세</span>
        <strong>{market ? stored : "—"}</strong>
        <small>{market ? "승인된 저장 관측값" : "승인 전 비활성"}</small>
      </div>
      <div>
        <span>자동 거래</span>
        <strong>OFF</strong>
        <small>주문·외부 MCP 차단</small>
      </div>
      <div>
        <span>시스템 모드</span>
        <strong>{market ? "MARKET READ" : "FIXTURE"}</strong>
        <small>
          {market ? "저장 데이터 조회 · 거래 OFF" : "합성 데이터 전용"}
        </small>
      </div>
    </div>
  );
}

function MarketThermometer() {
  const snapshot = useAuthorizedSnapshot();
  const point = snapshot?.data.find(
    (item) => item.series_id === "CNN_FEAR_GREED_CNN",
  );
  const score = point?.value == null ? NaN : Number(point.value);
  const valid = Number.isFinite(score) && score >= 0 && score <= 100;
  const blocked = point?.collector_status === "blocked";
  return (
    <section className="panel thermometer-panel" aria-label="시장 온도계">
      <div>
        <p className="eyebrow">MARKET SENTIMENT</p>
        <h2>시장 온도계</h2>
        <p className="subline">CNN Fear &amp; Greed · 검증된 수집 근거 필요</p>
      </div>
      <div className="thermometer-content">
        <span className="thermometer-value">{valid ? score : "—"}</span>
        <div>
          <div
            className="thermometer-track"
            aria-label={
              valid ? "승인된 심리 지표 " + score : "확인된 심리 지표 없음"
            }
          >
            {valid && (
              <span
                style={{
                  display: "block",
                  width: score + "%",
                  height: "100%",
                  background: "currentColor",
                }}
              />
            )}
          </div>
          <div className="thermometer-legend">
            <span>EXTREME FEAR</span>
            <span>NEUTRAL</span>
            <span>EXTREME GREED</span>
          </div>
        </div>
      </div>
      <p className="indicator-note">
        {blocked && "CNN 자동 수집 중단 · 과거 검수값 표시 · "}
        {valid
          ? "원본 시각: " +
            (point?.source_event_at ?? "미확인") +
            " · " +
            point?.quality
          : "실제 지표 수집 권한이 확인되기 전에는 점수와 포인터를 표시하지 않습니다."}
      </p>
    </section>
  );
}

function OfficialEventsPanel() {
  const [source, setSource] = useState("");
  const session = useQuery({
    queryKey: ["auth", "session"],
    queryFn: hasAuthorizedSession,
    retry: false,
    staleTime: 30_000,
  });
  const events = useQuery({
    queryKey: ["official-events", "approved", source],
    queryFn: ({ signal }) => getOfficialEvents(source || undefined, signal),
    enabled: session.data === true && !session.isError,
    retry: false,
    staleTime: 60_000,
  });
  return (
    <section className="panel" aria-label="경제지표 발표·수정 이력">
      <p className="eyebrow">OFFICIAL RELEASES / POINT-IN-TIME</p>
      <h2>경제지표 발표·수정 이력</h2>
      <p className="subline">
        이용 목적에 맞는 공식 데이터 보관·열람 권한과 계정 인증을 확인합니다.
        발표 시각이 확인되지 않으면 임의로 채우지 않습니다.
      </p>
      <label>
        공식 공급원{" "}
        <select
          value={source}
          onChange={(event) => setSource(event.target.value)}
        >
          <option value="">전체 (최근 수신 30건)</option>
          {[
            "bls",
            "bea",
            "census",
            "fred",
            "fed",
            "boe",
            "ecb",
            "boj",
            "sec_edgar",
          ].map((id) => (
            <option key={id} value={id}>
              {id}
            </option>
          ))}
        </select>
      </label>
      {session.data !== true || session.isError ? (
        <p className="panel-empty">
          인증 및 제공자 권한 확인 전 — 표시 가능한 공식 발표값이 없습니다.
        </p>
      ) : events.isError ? (
        <p className="panel-empty" role="status">
          공식 데이터 연결 또는 제공 권한을 확인할 수 없습니다.
        </p>
      ) : events.isPending ? (
        <p className="panel-empty" role="status">
          검증된 공식 관측값을 조회 중입니다.
        </p>
      ) : events.data.data.length === 0 ? (
        <p className="panel-empty">
          이 계정에 제공 가능한 승인된 공식 관측값이 없습니다.
        </p>
      ) : (
        <>
          {events.data.data.some((event) => event.source_id === "bls") && (
            <p className="subline">
              BLS API 조회일은 각 행의 개정별 최초 관측(UTC)을 참고하십시오.
              BLS.gov cannot vouch for the data or analyses derived from these
              data after the data have been retrieved from BLS.gov.
            </p>
          )}
          {events.data.data.some((event) => event.source_id === "ecb") && (
            <p className="subline">
              Source: ECB statistics. 원본 관측값·단위 유지.
            </p>
          )}
          {events.data.data.some(
            (event) =>
              event.event_key.startsWith("BOJ_EFFECTIVE_CALL_RATE:") &&
              event.source_id === "boj",
          ) && (
            <p className="subline">
              This service uses the API provided by the "Bank of Japan
              Time-Series Data Search." The Bank of Japan does not guarantee the
              content of the service.
            </p>
          )}
          <Suspense fallback={<p role="status">경제 지표 그래프 로딩 중…</p>}>
            <OfficialHistory page={events.data} />
          </Suspense>
          <div className="official-events-table-wrap">
            <table className="official-events-table">
              <thead>
                <tr>
                  <th scope="col">지표</th>
                  <th scope="col">Actual</th>
                  <th scope="col">Forecast</th>
                  <th scope="col">Revision</th>
                  <th scope="col">예정 (UTC / 원본 날짜)</th>
                  <th scope="col">동일 기간 일정 근거</th>
                  <th scope="col">실제 발표 (UTC)</th>
                  <th scope="col">개정별 최초 관측 (UTC)</th>
                  <th scope="col">조회 가능 (UTC)</th>
                  <th scope="col">원본</th>
                </tr>
              </thead>
              <tbody>
                {events.data.data.map((event) => (
                  <tr
                    key={
                      event.source_id +
                      ":" +
                      event.event_key +
                      ":" +
                      event.revision
                    }
                  >
                    <td>
                      {event.calendar?.title ?? event.event_key}
                      {event.rate_kind && (
                        <div>
                          {
                            {
                              target_lower: "정책 목표 하단",
                              target_upper: "정책 목표 상단",
                              policy_rate: "정책금리 관측값",
                              market_effective_rate: "시장 실효금리",
                            }[event.rate_kind]
                          }
                          {" · "}
                          {event.rate_date_role === "decision_date"
                            ? "결정일"
                            : "관측일"}
                          : {event.rate_reference_date ?? "미확인"}
                          {" · 발효일: "}
                          {event.rate_effective_date ?? "미확인"}
                        </div>
                      )}
                    </td>
                    <td>
                      {event.actual ?? "—"} {event.unit}
                    </td>
                    <td>{event.forecast ?? "—"}</td>
                    <td>{event.revision}</td>
                    <td>
                      {event.scheduled_at ??
                        (event.calendar?.date_only
                          ? event.calendar.date_only + " (시간 미확인)"
                          : "—")}
                    </td>
                    <td>
                      {event.period_match ? (
                        <>
                          <a
                            href={event.period_match.source_url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            {event.period_match.scheduled_at ??
                              event.period_match.date_only ??
                              "공식 일정"}
                          </a>
                          <div>동일 기간 참조 · 실제 발표 시각 아님</div>
                        </>
                      ) : event.link_status === "ambiguous" ? (
                        "복수 후보 — 미확정"
                      ) : event.link_status === "context_incomplete" ? (
                        "일정 근거 불완전"
                      ) : (
                        "—"
                      )}
                    </td>
                    <td>{event.released_at ?? "—"}</td>
                    <td>{event.first_seen_at}</td>
                    <td>{event.available_at}</td>
                    <td>
                      <a
                        href={event.source_url}
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        {event.source_id}
                      </a>
                      {event.policy_review_id && (
                        <div title={event.policy_review_id}>
                          독립 정책 검수 기록
                        </div>
                      )}
                      {event.policy_document_sha256 && (
                        <div title={event.policy_document_sha256}>
                          문서 SHA-256:{" "}
                          {event.policy_document_sha256.slice(0, 12)}…
                        </div>
                      )}
                      {event.response_sha256 && (
                        <div title={event.response_sha256}>
                          응답 SHA-256: {event.response_sha256.slice(0, 12)}…
                          {" · 수집 권한 버전: "}
                          {event.capture_permission_version}
                        </div>
                      )}
                      {event.fred_realtime_start && event.fred_realtime_end && (
                        <div>
                          FRED 조회 범위: {event.fred_realtime_start} ~{" "}
                          {event.fred_realtime_end} (발표 시각 아님)
                        </div>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}

export function TypedDataPage() {
  const { panel } = useParams();
  return (
    <div className="dashboard-view">
      <div className="page-heading">
        <div>
          <p className="eyebrow">AUTHORIZED DATA</p>
          <h1>전용 데이터 조회</h1>
        </div>
        <Link className="outline-button" to="/indicators">
          전체 지표
        </Link>
      </div>
      {panel === "official-events" ? (
        <OfficialEventsPanel />
      ) : panel === "guidance" ? (
        <CorporateGuidancePanel />
      ) : panel === "expiry" ? (
        <ExpiryCalendarPanel />
      ) : panel === "binance-options" ? (
        <BinanceOptionsPanel />
      ) : panel === "seibro" ? (
        <SeibroPanel />
      ) : panel?.startsWith("manual-") &&
        Object.hasOwn(MANUAL_LABELS, panel.slice(7)) ? (
        <ManualReferencePanel series={panel.slice(7)} />
      ) : (
        <p>지원하지 않는 데이터 패널입니다.</p>
      )}
    </div>
  );
}

export function DashboardHome() {
  const market = useAuthorizedSnapshot();
  const health = useQuery({
    queryKey: ["health"],
    queryFn: getHealth,
    retry: false,
  });
  const dashboard = useDashboard();
  // The home reference card must not depend on the unfiltered catalog cursor.
  const sentiment = useDashboard("sentiment");
  const stream = useFixtureStream();
  const data = useMemo(
    () => dashboard.data?.pages.flatMap((p) => p.data) ?? [],
    [dashboard.data],
  );
  const fixture = data.find((row) => row.indicator_id === "FIXTURE_PRICE");
  const doughcon =
    sentiment.data?.pages
      .flatMap((p) => p.data)
      .find((row) => row.indicator_id === "PENTAGON_PIZZA_PIZZINT") ??
    data.find((row) => row.indicator_id === "PENTAGON_PIZZA_PIZZINT");
  return (
    <div className="dashboard-view">
      <div className="page-heading">
        <div>
          <p className="eyebrow">AUTO-AXE / MARKET OVERVIEW</p>
          <h1>시장 대시보드</h1>
          <p>
            {market
              ? "승인된 저장 관측값과 합성 검증 데이터를 구분하여 표시합니다."
              : "실시간 금융 데이터가 아닌 합성 Fixture 기반 개발 화면입니다."}
          </p>
        </div>
        <StreamBadge status={stream} />
      </div>
      <SummaryStrip total={data.length} />
      <MarketThermometer />
      <section className="section-block" aria-label="기준금리 전망">
        <div className="section-title">
          <div>
            <p className="eyebrow">FOMC / INTEREST RATES</p>
            <h2>미국 기준금리 전망</h2>
          </div>
        </div>
        <div className="indicator-grid">
          <FedWatchCard />
        </div>
      </section>
      <Suspense fallback={<p role="status">CNN 그래프 로딩 중…</p>}>
        <CnnPanel />
      </Suspense>
      {health.isError && (
        <p className="error" role="alert">
          개발 API 연결 상태를 확인할 수 없습니다.
        </p>
      )}
      {dashboard.isError && (
        <p className="error" role="alert">
          지표를 불러오지 못했습니다. 다시 연결하거나 새로고침하세요.
        </p>
      )}
      <section className="section-block" aria-label="롱숏 비율">
        <div className="section-title">
          <div>
            <p className="eyebrow">WATCHLIST</p>
            <h2>주요 시세</h2>
          </div>
          <Link to="/indicators">전체 지표 보기</Link>
        </div>
        <RatioPanel />
        <div className="quote-grid">
          {[
            "BITCOIN_BINANCE_SPOT",
            "GOLD_BINANCE_PERP",
            "SILVER_BINANCE_PERP",
            "COPPER_BINANCE_PERP",
            "WTI_BINANCE_PERP",
            "BRENT_BINANCE_PERP",
            "VIX",
            "UST_2Y_TOSS",
            "NASDAQ100_MEXC_PERP_USDT",
            "NASDAQ100_MEXC_PERP_USDT_WS",
            "NASDAQ100_BINANCE_QQQ_PERP_USDT",
          ].map((id) => {
            const row = data.find((item) => item.indicator_id === id);
            return row ? (
              <IndicatorCard key={id} row={row} expandRatio />
            ) : null;
          })}
        </div>
      </section>
      {doughcon && (
        <section className="section-block" key={doughcon.indicator_id}>
          <div className="section-title">
            <h2>참고 지표</h2>
          </div>
          <div className="indicator-grid">
            <IndicatorCard row={doughcon} />
          </div>
        </section>
      )}
      <OfficialEventsPanel />
      <CorporateGuidancePanel />
      <ExpiryCalendarPanel />
      <BinanceOptionsPanel />
      <SeibroPanel />
      <section className="section-block">
        <div className="section-title">
          <div>
            <p className="eyebrow">DEVELOPMENT</p>
            <h2>합성 검증 값</h2>
          </div>
        </div>
        {fixture && (
          <div className="fixture-panel">
            <IndicatorCard row={fixture} />
            <p>
              합성 가격 123.45는 API 및 UI 데이터 계약 검증용입니다. 실거래
              시세로 사용하지 않습니다.
            </p>
          </div>
        )}
        {fixture && (
          <Suspense fallback={<p role="status">합성 차트 로딩 중…</p>}>
            <FixtureChart />
          </Suspense>
        )}
      </section>
      {dashboard.hasNextPage && (
        <button
          className="outline-button"
          onClick={() => {
            void dashboard.fetchNextPage();
          }}
        >
          지표 더 가져오기
        </button>
      )}
    </div>
  );
}

export function IndicatorsPage() {
  const [category, setCategory] = useState<string | undefined>();
  const [search, setSearch] = useState("");
  const [order, setOrder] = useState<CatalogOrder>("registry");
  const [favoritesOnly, setFavoritesOnly] = useState(false);
  const favorites = useUi((state) => state.favoriteIndicatorIds);
  const toggleFavorite = useUi((state) => state.toggleFavoriteIndicator);
  const complete = !!search.trim() || order !== "registry" || favoritesOnly;
  const queryClient = useQueryClient();
  useEffect(() => {
    if (!complete)
      void queryClient.cancelQueries({
        queryKey: ["dashboard", "complete-catalog", category ?? "all"],
        exact: true,
      });
  }, [complete, category, queryClient]);
  const dashboard = useDashboard(category, !complete);
  const catalog = useQuery({
    queryKey: ["dashboard", "complete-catalog", category ?? "all"],
    queryFn: ({ signal }) => getCompleteIndicatorCatalog(category, signal),
    enabled: complete,
    retry: false,
    staleTime: 10_000,
  });
  const active = complete ? catalog : dashboard;
  const data = active.isError
    ? []
    : complete
      ? filterIndicatorCatalog(
          catalog.data ?? [],
          search,
          order,
          favoritesOnly,
          favorites,
        )
      : (dashboard.data?.pages.flatMap((p) => p.data) ?? []);
  return (
    <div className="dashboard-view">
      <div className="page-heading">
        <div>
          <p className="eyebrow">DATA CATALOG</p>
          <h1>지표 탐색</h1>
          <p>권한이 확인되지 않은 수집기는 값 대신 데이터 상태를 표시합니다.</p>
        </div>
      </div>
      <div className="category-list" role="group" aria-label="지표 카테고리">
        <button
          className={!category ? "selected" : ""}
          aria-pressed={!category}
          onClick={() => setCategory(undefined)}
        >
          전체
        </button>
        {CATEGORIES.map(({ id, title }) => (
          <button
            className={category === id ? "selected" : ""}
            aria-pressed={category === id}
            key={id}
            onClick={() => setCategory(id)}
          >
            {title}
          </button>
        ))}
      </div>
      <div
        className="catalog-controls"
        role="group"
        aria-label="지표 탐색 조건"
      >
        <label>
          지표 검색
          <input
            type="search"
            value={search}
            maxLength={100}
            placeholder="이름, ID, 공급원, 단위"
            onChange={(event) => setSearch(event.target.value)}
          />
        </label>
        <label>
          정렬
          <select
            value={order}
            onChange={(event) => setOrder(event.target.value as CatalogOrder)}
          >
            <option value="registry">기본 순서</option>
            <option value="name-asc">이름 오름차순</option>
            <option value="name-desc">이름 내림차순</option>
          </select>
        </label>
        <button
          type="button"
          className="outline-button"
          aria-pressed={favoritesOnly}
          onClick={() => setFavoritesOnly(!favoritesOnly)}
        >
          즐겨찾기만
        </button>
        <span className="indicator-note">
          즐겨찾기는 현재 탭에서만 유지됩니다.
        </span>
      </div>
      {active.isError && (
        <p className="error" role="alert">
          지표 목록을 불러오지 못했습니다.
          <button
            className="outline-button"
            onClick={() => void active.refetch()}
          >
            다시 조회
          </button>
        </p>
      )}
      {active.isPending && (
        <p role="status">
          {complete ? "전체 목록 조회 중..." : "데이터 조회 중..."}
        </p>
      )}
      {!active.isError && !active.isPending && (
        <p role="status" className="indicator-note">
          {complete ? "검색 결과" : "불러온 지표"} {data.length}개
          {!complete && dashboard.hasNextPage && " · 추가 페이지 있음"}
          {data.length === 0 && " · 조건에 맞는 지표가 없습니다."}
        </p>
      )}
      <div className="indicator-grid">
        {data.map((row) => (
          <div className="catalog-card" key={row.indicator_id}>
            <button
              type="button"
              className="catalog-favorite"
              aria-label={row.label + " 즐겨찾기"}
              aria-pressed={favorites.includes(row.indicator_id)}
              onClick={() => toggleFavorite(row.indicator_id)}
            >
              <span aria-hidden="true">
                {favorites.includes(row.indicator_id) ? "★" : "☆"}
              </span>
              즐겨찾기
            </button>
            <IndicatorCard row={row} />
          </div>
        ))}
      </div>
      {!complete && !dashboard.isError && dashboard.hasNextPage && (
        <button
          className="outline-button"
          disabled={dashboard.isFetchingNextPage}
          onClick={() => {
            void dashboard.fetchNextPage();
          }}
        >
          더 보기
        </button>
      )}
    </div>
  );
}

type HistoryRange = "all" | "1" | "30" | "90" | "365";

export function withinHistoryRange(
  page: ApprovedMarketPage,
  range: HistoryRange,
): ApprovedMarketPage {
  if (range === "all") return page;
  const end = Date.parse(page.meta.as_of);
  const start = end - Number(range) * 86_400_000;
  return {
    ...page,
    data: page.data.filter((point) => {
      const day =
        point.bar?.session_date ??
        (page.meta.series_id.endsWith("_DAILY_OHLCV") ? point.event_key : null);
      const stamp = Date.parse(
        day ??
          (page.meta.series_id.startsWith("US_STOCK_DAILY_CUM_VOLUME_1S_")
            ? point.received_at
            : (point.source_event_at ?? "")),
      );
      return Number.isFinite(stamp) && stamp >= start && stamp <= end;
    }),
  };
}

export function MarketDetailPage() {
  const { instrumentId } = useParams();
  return <MarketDetail key={instrumentId} instrumentId={instrumentId} />;
}

function MarketDetail({ instrumentId }: { instrumentId?: string }) {
  const dashboard = useDashboard();
  const session = useAuthorizedSession();
  const data = dashboard.data?.pages.flatMap((p) => p.data) ?? [];
  const selected = data.find((row) => row.indicator_id === instrumentId);
  return (
    <div className="dashboard-view">
      <div className="page-heading">
        <div>
          <p className="eyebrow">MARKET DETAILS</p>
          <h1>{selected?.label ?? instrumentId}</h1>
          <p>시장 원본·계약·원본 시각 및 품질 상태를 분리하여 표시합니다.</p>
        </div>
        <Link className="outline-button" to="/">
          대시보드
        </Link>
      </div>
      {selected && (
        <div className="indicator-grid">
          <IndicatorCard row={selected} />
        </div>
      )}
      <div className="panel">
        <p className="eyebrow">PRICE HISTORY</p>
        <h2>시계열 차트</h2>
        {selected?.source_id === "fixture" ? (
          <Suspense fallback={<p>합성 차트 로딩 중…</p>}>
            <FixtureChart />
          </Suspense>
        ) : session.data !== true ||
          session.isError ||
          !instrumentId ||
          instrumentId === "FIXTURE_PRICE" ? (
          <p className="panel-empty">
            시세 내역은 인증 및 해당 계정의 열람 권한이 확인된 경우에만
            조회합니다.
          </p>
        ) : (
          <AuthorizedMarketHistory instrumentId={instrumentId} />
        )}
      </div>
      {instrumentId && (
        <ProductRatioPanel key={instrumentId} instrumentId={instrumentId} />
      )}
    </div>
  );
}

type HistoryView = {
  range: HistoryRange;
  quality: HistoryQuality | "all";
  cursor: string | null;
  page: number;
  generation: number;
  anchor?: Pick<
    PagedMarketPage["meta"],
    "as_of" | "snapshot_version" | "range_start" | "range_end" | "time_basis"
  >;
};

const historyTimeBasis = {
  source_event_at: "원본 시각 (UTC)",
  received_at: "수신 시각 (UTC)",
  session_date: "거래 세션 날짜",
};

function AuthorizedMarketHistory({ instrumentId }: { instrumentId: string }) {
  const instance = useId();
  const queryClient = useQueryClient();
  const [view, setView] = useState<HistoryView>({
    range: "all",
    quality: "all",
    cursor: null,
    page: 1,
    generation: 0,
  });
  const reset = (
    filters: Partial<Pick<HistoryView, "range" | "quality">> = {},
  ) =>
    setView((old) => ({
      range: filters.range ?? old.range,
      quality: filters.quality ?? old.quality,
      cursor: null,
      page: 1,
      generation: old.generation + 1,
    }));
  const history = useQuery({
    queryKey: [
      "authorized",
      "history",
      instrumentId,
      "paged",
      instance,
      view.range,
      view.quality,
      view.cursor,
      view.generation,
    ],
    queryFn: async ({ signal }) => {
      const authorized = () =>
        queryClient.getQueryData(["auth", "session"]) === true &&
        !signal.aborted;
      if (!authorized()) throw new Error("시계열 권한 확인 필요");
      const page = await getPagedMarketSeries(instrumentId, {
        rangeDays: view.range === "all" ? undefined : Number(view.range),
        quality: view.quality === "all" ? undefined : view.quality,
        cursor: view.cursor,
        signal,
      });
      if (!authorized()) throw new Error("시계열 권한 확인 필요");
      const anchor = view.anchor;
      if (
        anchor &&
        (page.meta.as_of !== anchor.as_of ||
          page.meta.snapshot_version !== anchor.snapshot_version ||
          page.meta.range_start !== anchor.range_start ||
          page.meta.range_end !== anchor.range_end ||
          page.meta.time_basis !== anchor.time_basis)
      )
        throw new Error("시계열 페이지 기준 불일치");
      return page;
    },
    retry: false,
    gcTime: 0,
    refetchInterval: 15_000,
  });
  const visible = history.isError ? undefined : history.data;
  const next = () => {
    if (!visible?.meta.next_cursor || history.isFetching) return;
    const {
      as_of,
      snapshot_version,
      range_start,
      range_end,
      time_basis,
      next_cursor,
    } = visible.meta;
    setView((old) => ({
      ...old,
      cursor: next_cursor,
      page: old.page + 1,
      anchor: { as_of, snapshot_version, range_start, range_end, time_basis },
    }));
  };
  return (
    <>
      <div className="segment-tabs" role="group" aria-label="저장 이력 기간">
        {(
          [
            ["1", "1일"],
            ["30", "30일"],
            ["90", "90일"],
            ["365", "1년"],
            ["all", "조회 전체"],
          ] as const
        ).map(([key, label]) => (
          <button
            key={key}
            aria-pressed={view.range === key}
            onClick={() => reset({ range: key })}
          >
            {label}
          </button>
        ))}
        <button onClick={() => reset()}>저장 이력 새로고침</button>
      </div>
      <label>
        저장 이력 품질{" "}
        <select
          value={view.quality}
          onChange={(event) =>
            reset({ quality: event.target.value as HistoryView["quality"] })
          }
        >
          <option value="all">전체 품질</option>
          {historyQualities.map((quality) => (
            <option key={quality} value={quality}>
              {quality}
            </option>
          ))}
        </select>
      </label>
      <p className="indicator-note">
        서버 기간·품질 필터 · 페이지당 최대 200건 · 전체 기간 수집을 보장하지
        않음
      </p>
      <div className="segment-tabs" role="group" aria-label="저장 이력 페이지">
        <button
          disabled={view.page === 1 && !history.isError}
          onClick={() => reset()}
        >
          처음/최신으로
        </button>
        <button
          disabled={!visible?.meta.next_cursor || history.isFetching}
          onClick={next}
        >
          이전 이력 더 보기
        </button>
      </div>
      {history.isPending ? (
        <p className="panel-empty" role="status">
          승인된 시계열 조회 중…
        </p>
      ) : history.isError || !visible ? (
        <p className="panel-empty" role="status">
          해당 시계열의 제공 권한 또는 연결을 확인할 수 없습니다.
        </p>
      ) : (
        <>
          <p className="indicator-note">
            승인된 저장 관측값 · {visible.meta.source_id} · {visible.meta.unit}
            {" · 조회 기준 (UTC): "}
            {visible.meta.as_of}
          </p>
          <p className="indicator-note">
            기간 기준:{" "}
            {visible.meta.time_basis
              ? historyTimeBasis[visible.meta.time_basis]
              : "미확인"}
            {visible.meta.range_start && visible.meta.range_end
              ? ` · ${visible.meta.range_start} 이상 ~ ${visible.meta.range_end} 미만`
              : " · 조회 전체"}
          </p>
          <p role="status">
            현재 페이지 {view.page} · 표시 {visible.data.length}건
          </p>
          {visible.meta.scanned_count !== null && (
            <p className="indicator-note">
              현재 페이지 검사 {visible.meta.scanned_count}건 (전체 건수 아님)
            </p>
          )}
          {visible.data.length === 0 ? (
            <p className="panel-empty">
              {visible.meta.next_cursor
                ? "이 페이지에는 조건에 맞는 관측값이 없습니다. 이전 이력을 계속 조회할 수 있습니다."
                : "승인된 관측값이 없습니다."}
            </p>
          ) : view.quality !== "all" ? (
            <p className="indicator-note">
              품질 필터가 중간 관측값을 제외할 수 있어 표만 표시합니다.
            </p>
          ) : (
            <Suspense fallback={<p>승인된 차트 로딩 중…</p>}>
              <ApprovedChart page={visible} />
            </Suspense>
          )}
          {visible.data.length > 0 && (
            <div className="official-events-table-wrap">
              <table className="official-events-table">
                <thead>
                  <tr>
                    <th scope="col">원본 시각 (UTC)</th>
                    <th scope="col">수신 시각 (UTC)</th>
                    <th scope="col">조회 가능 시각 (UTC)</th>
                    <th scope="col">값</th>
                    <th scope="col">품질</th>
                    <th scope="col">개정</th>
                  </tr>
                </thead>
                <tbody>
                  {visible.data.map((point) => (
                    <tr key={point.event_key + ":" + point.revision}>
                      <td>
                        {point.source_event_at ??
                          (instrumentId === "UST_2Y_TOSS"
                            ? "—"
                            : "원본 시각 미확인")}
                      </td>
                      <td>{point.received_at}</td>
                      <td>{point.available_at}</td>
                      <td>
                        {point.value ?? "—"} {visible.meta.unit}
                        {!instrumentId?.startsWith("DRAM_DDR5_") &&
                          point.unit_basis === "user_configured" &&
                          point.source_unit_verified === false && (
                            <div>사용자 지정 단위 · 원본 미확인</div>
                          )}
                      </td>
                      <td>{point.quality}</td>
                      <td>{point.revision}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </>
  );
}
