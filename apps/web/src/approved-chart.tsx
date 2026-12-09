import { useEffect, useMemo, useRef, useState } from "react";
import * as echarts from "echarts/core";
import {
  BarChart,
  CandlestickChart,
  LineChart,
  ScatterChart,
} from "echarts/charts";
import {
  GridComponent,
  LegendComponent,
  TooltipComponent,
} from "echarts/components";
import { SVGRenderer } from "echarts/renderers";

import type { ApprovedMarketPage, OfficialEventsPage } from "./api";

echarts.use([
  BarChart,
  CandlestickChart,
  LineChart,
  ScatterChart,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  SVGRenderer,
]);

export function ApprovedChart({ page }: { page: ApprovedMarketPage }) {
  const daily = page.data
    .flatMap((item) => {
      const date = item.bar?.session_date ?? item.event_key;
      return /^\d{4}-\d{2}-\d{2}$/.test(date)
        ? [{ date, bar: item.bar ?? null }]
        : [];
    })
    .sort((a, b) => a.date.localeCompare(b.date));
  const fundamentals = page.data[0]?.fundamentals;
  if (page.meta.series_id.endsWith("_DAILY_OHLCV"))
    return daily.some((row) => row.bar !== null) ? (
      <DailyChart rows={daily} latestFeatures={page.data[0]?.bar?.features} />
    ) : (
      <p>확정된 조정 일봉이 없습니다.</p>
    );
  if (fundamentals)
    return (
      <div>
        <p>수집 당시 재무 지표 · 과거 발표 시각 미검증</p>
        <dl>
          {Object.entries(fundamentals).map(([key, value]) => (
            <div key={key}>
              <dt>{key}</dt>
              <dd>{value ?? "—"}</dd>
            </div>
          ))}
        </dl>
      </div>
    );
  return <LineHistory page={page} />;
}

type DailyBar = NonNullable<ApprovedMarketPage["data"][number]["bar"]>;
type DailyRow = { date: string; bar: DailyBar | null };

const overlayKeys = [
  "SMA_5",
  "SMA_20",
  "SMA_60",
  "SMA_120",
  "SMA_200",
  "EMA_12",
  "EMA_26",
  "HIGH_5D",
  "HIGH_10D",
  "HIGH_20D",
  "LOW_5D",
  "LOW_10D",
  "LOW_20D",
] as const;

function numberOrNull(value: string | null | undefined) {
  return value != null && value.trim() !== "" && Number.isFinite(Number(value))
    ? Number(value)
    : null;
}

export function OfficialHistory({ page }: { page: OfficialEventsPage }) {
  const [selected, setSelected] = useState("");
  const root = useRef<HTMLDivElement>(null);
  const groups = useMemo(() => {
    const result = new Map<
      string,
      Map<string, OfficialEventsPage["data"][number]>
    >();
    for (const event of page.data) {
      const metric =
        event.metric_id ??
        (event.rate_kind ? event.event_key.split(":")[0] : null);
      const period = event.reference_period ?? event.rate_reference_date;
      if (!metric || !period || event.calendar) continue;
      const key = [
        event.source_id,
        metric,
        event.unit,
        event.rate_kind ?? "",
      ].join(" · ");
      const group = result.get(key) ?? new Map();
      const prior = group.get(period);
      if (!prior || prior.revision < event.revision) group.set(period, event);
      result.set(key, group);
    }
    return result;
  }, [page]);
  const choices = [...groups.keys()].sort();
  const key = groups.has(selected) ? selected : (choices[0] ?? "");
  const rows = useMemo(
    () => [...(groups.get(key) ?? [])].sort(([a], [b]) => a.localeCompare(b)),
    [groups, key],
  );
  useEffect(() => {
    if (!root.current?.clientWidth || !rows.length) return;
    const chart = echarts.init(root.current, undefined, { renderer: "svg" });
    chart.setOption({
      animation: false,
      tooltip: { trigger: "axis" },
      grid: { left: 65, right: 20, top: 18, bottom: 50 },
      xAxis: {
        type: "category",
        data: rows.map(([period]) => period),
        axisLabel: { color: "#96aec8", rotate: 25 },
      },
      yAxis: { type: "value", axisLabel: { color: "#96aec8" } },
      series: [
        {
          type: "bar",
          name: "Actual",
          data: rows.map(([, event]) => numberOrNull(event.actual)),
          itemStyle: { color: "#72c4a5" },
        },
      ],
    });
    const resize = () => chart.resize();
    window.addEventListener("resize", resize);
    return () => {
      window.removeEventListener("resize", resize);
      chart.dispose();
    };
  }, [rows]);
  if (!choices.length) return null;
  return (
    <div className="demo-chart">
      <label>
        경제·정책 지표 그래프{" "}
        <select value={key} onChange={(e) => setSelected(e.target.value)}>
          {choices.map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
        </select>
      </label>
      <p>
        조회된 동일 공급원·지표·단위의 기간별 Actual · 최신 가용 개정 · 발표
        시각이나 당시 시장 컨센서스 아님 · 전체 기간 이력 보장 안 함
      </p>
      <div
        ref={root}
        role="img"
        aria-label="공식 경제·정책 지표 기간별 관측값"
        style={{ height: 270, width: "100%" }}
      />
      <p>
        {rows.length}개 기간 ·{" "}
        {rows
          .map(([period, event]) => period + ": " + (event.actual ?? "—"))
          .join(" / ")}
      </p>
    </div>
  );
}

function DailyChart({
  rows,
  latestFeatures,
}: {
  rows: DailyRow[];
  latestFeatures: DailyBar["features"] | undefined;
}) {
  const root = useRef<HTMLDivElement>(null);
  const [mode, setMode] = useState<"candlestick" | "line">("candlestick");
  const [overlays, setOverlays] = useState<string[]>([]);
  useEffect(() => {
    const host = root.current;
    if (!host || !host.clientWidth) return;
    const chart = echarts.init(host, undefined, { renderer: "svg" });
    const dates = rows.map((row) => row.date);
    chart.setOption({
      animation: false,
      tooltip: { trigger: "axis", confine: true },
      legend: { show: overlays.length > 0, textStyle: { color: "#96aec8" } },
      grid: [
        { left: 65, right: 18, top: overlays.length ? 40 : 12, height: "54%" },
        { left: 65, right: 18, top: "76%", height: "16%" },
      ],
      xAxis: [
        { type: "category", data: dates, axisLabel: { show: false } },
        {
          type: "category",
          data: dates,
          gridIndex: 1,
          axisLabel: { color: "#96aec8" },
        },
      ],
      yAxis: [
        { scale: true, axisLabel: { color: "#96aec8" } },
        { gridIndex: 1, axisLabel: { color: "#96aec8" } },
      ],
      series: [
        mode === "candlestick"
          ? {
              type: "candlestick",
              name: "조정 OHLC",
              data: rows.map(({ bar: r }) =>
                r
                  ? [
                      Number(r.open),
                      Number(r.close),
                      Number(r.low),
                      Number(r.high),
                    ]
                  : ["-", "-", "-", "-"],
              ),
              itemStyle: {
                color: "#ef646b",
                color0: "#478ce8",
                borderColor: "#ef646b",
                borderColor0: "#478ce8",
              },
            }
          : {
              type: "line",
              name: "조정 종가",
              data: rows.map((r) => numberOrNull(r.bar?.close)),
              connectNulls: false,
              showSymbol: false,
            },
        {
          type: "bar",
          name: "거래량",
          xAxisIndex: 1,
          yAxisIndex: 1,
          data: rows.map((r) => numberOrNull(r.bar?.volume)),
        },
        ...overlays.map((key) => ({
          type: "line",
          name: key,
          data: rows.map((r) => numberOrNull(r.bar?.features[key])),
          connectNulls: false,
          showSymbol: false,
        })),
      ],
    });
    const resize = () => chart.resize();
    // A container can change size without a window resize (responsive layout).
    const observer =
      typeof ResizeObserver !== "undefined" ? new ResizeObserver(resize) : null;
    if (observer) observer.observe(host);
    else window.addEventListener("resize", resize);
    return () => {
      observer?.disconnect();
      if (!observer) window.removeEventListener("resize", resize);
      chart.dispose();
    };
  }, [rows, mode, overlays]);
  return (
    <div className="demo-chart">
      <p>조정 확정 일봉 · 검수된 세션 기준, 과거 시점 유효성 미검증</p>
      <div role="group" aria-label="일봉 차트 형식" className="segment-tabs">
        <button
          aria-pressed={mode === "candlestick"}
          onClick={() => setMode("candlestick")}
        >
          캔들
        </button>
        <button aria-pressed={mode === "line"} onClick={() => setMode("line")}>
          종가선
        </button>
      </div>
      <details>
        <summary>기술지표 오버레이 (저장된 확정봉 기준)</summary>
        <div
          className="segment-tabs"
          role="group"
          aria-label="기술지표 오버레이"
        >
          {overlayKeys.map((key) => (
            <button
              key={key}
              aria-pressed={overlays.includes(key)}
              disabled={
                !rows.some((r) => numberOrNull(r.bar?.features[key]) !== null)
              }
              onClick={() =>
                setOverlays((old) =>
                  old.includes(key)
                    ? old.filter((k) => k !== key)
                    : [...old, key],
                )
              }
            >
              {key}
            </button>
          ))}
        </div>
      </details>
      <p>
        무효화된 저장 세션은 결측으로 표시합니다. 저장되지 않은 세션의 존재
        여부는 추정하지 않습니다.
      </p>
      <div
        ref={root}
        role="img"
        aria-label="조정 일봉 및 거래량"
        style={{ height: 380, width: "100%", overflow: "hidden" }}
      />
      <dl>
        {Object.entries(latestFeatures ?? {}).map(([key, value]) => (
          <div key={key}>
            <dt>{key}</dt>
            <dd>{value ?? "워밍업"}</dd>
          </div>
        ))}
      </dl>
      {!latestFeatures && <p>최신 세션 기술지표를 확인할 수 없습니다.</p>}
    </div>
  );
}

function LineHistory({ page }: { page: ApprovedMarketPage }) {
  const root = useRef<HTMLDivElement>(null);
  const localVolume = page.meta.series_id.startsWith(
    "US_STOCK_DAILY_CUM_VOLUME_1S_",
  );
  const regularPrice = page.meta.series_id.endsWith("_REGULAR_PRICE");
  const rows = useMemo(
    () =>
      [...page.data]
        .filter((item) => localVolume || item.source_event_at !== null)
        .sort((a, b) =>
          (localVolume
            ? a.received_at
            : (a.source_event_at ?? "")
          ).localeCompare(
            localVolume ? b.received_at : (b.source_event_at ?? ""),
          ),
        ),
    [page.data, localVolume],
  );
  // Delayed/unknown provider history is reference evidence, not a continuous
  // live quote. Never join it to the valid-observation line.
  const reference =
    !localVolume &&
    !regularPrice &&
    rows.some(
      (r) =>
        ["stale", "unknown", "session_closed"].includes(r.quality) &&
        numberOrNull(r.value) !== null,
    );
  useEffect(() => {
    if (!root.current || root.current.clientWidth === 0 || rows.length < 2)
      return;
    const chart = echarts.init(root.current, undefined, { renderer: "svg" });
    const timestamp = (item: ApprovedMarketPage["data"][number]) =>
      Date.parse(localVolume ? item.received_at : (item.source_event_at ?? ""));
    const mainValue = (r: ApprovedMarketPage["data"][number]) => {
      const allowed = regularPrice
        ? ["valid"]
        : localVolume
          ? ["valid", "no_update"]
          : ["valid", "manual_checked", "no_update"];
      return allowed.includes(r.quality) ? numberOrNull(r.value) : null;
    };
    chart.setOption({
      backgroundColor: "transparent",
      animation: false,
      useUTC: true,
      grid: { top: 18, left: 50, right: 20, bottom: 50 },
      xAxis: {
        type: "time",
        axisLabel: { color: "#96aec8", rotate: 25 },
        axisLine: {
          lineStyle: { color: "#345072" },
        },
      },
      yAxis: {
        type: "value",
        scale: true,
        axisLabel: { color: "#96aec8" },
        splitLine: { lineStyle: { color: "#263851" } },
      },
      tooltip: {
        trigger: "axis",
        backgroundColor: "#12263c",
        textStyle: { color: "#eaf2ff" },
      },
      series: [
        {
          type: "line",
          name: page.meta.series_id,
          data: rows.map((r) => [timestamp(r), mainValue(r)]),
          showSymbol: rows.length < 20,
          connectNulls: false,
          symbolSize: 5,
          lineStyle: { color: "#72c4a5", width: 2 },
          itemStyle: { color: "#72c4a5" },
        },
        ...(reference
          ? [
              {
                type: "scatter",
                name: "지연·미확인 참고값",
                data: rows
                  .filter((r) =>
                    ["stale", "unknown", "session_closed"].includes(r.quality),
                  )
                  .map((r) => [timestamp(r), numberOrNull(r.value)]),
                symbol: "diamond",
                symbolSize: 8,
                itemStyle: { color: "#d6a85d" },
              },
            ]
          : []),
      ],
    });
    const resize = () => chart.resize();
    window.addEventListener("resize", resize);
    return () => {
      window.removeEventListener("resize", resize);
      chart.dispose();
    };
  }, [page.meta.series_id, rows, localVolume, regularPrice, reference]);
  if (rows.length < 2)
    return (
      <p className="panel-empty">
        확인된 시점의 값이 2개 이상일 때만 시계열 차트를 그립니다.
      </p>
    );
  return (
    <div className="demo-chart" aria-label="승인된 과거 시세">
      <p className="eyebrow">
        APPROVED HISTORY · {page.meta.source_id} · {page.meta.unit}
      </p>
      {localVolume && (
        <p>
          로컬 1초 누적 거래량 샘플 · 원본 틱 1Hz 보장 아님 · 미수신/리셋/지연은
          결측
        </p>
      )}
      {reference && <p>◆ 지연·미확인 참고값 (연속 시세선에 포함하지 않음)</p>}
      <p>
        원본 시각 미확인 값은 표에서 확인합니다. 결측 및 무효화는 선을 연결하지
        않습니다.
      </p>
      <div
        ref={root}
        role="img"
        aria-label={
          localVolume
            ? "로컬 샘플 시각 기준 누적 거래량"
            : "승인된 원본 시각을 사용한 관측값 선 그래프"
        }
        style={{ height: 290, width: "100%" }}
      />
    </div>
  );
}
