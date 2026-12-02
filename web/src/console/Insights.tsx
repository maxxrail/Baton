// Insights: how much the agent resolves on its own, why it hands off, what customers contact
// support about, and where Watchtower found problems. Everything comes from /insights/summary
// and /insights/topics for the chosen date range (UTC, both ends inclusive).
//
// Charts are hand-written SVG. Channel colors are the first three categorical slots of the
// reference palette, in fixed order (validated: CVD-safe; orange and aqua are under 3:1 on
// white, so the chart always has a legend and a table view).

import { useCallback, useEffect, useState } from "react";
import { api, type AopRow, type Count, type DayCount, type InsightsSummary, type Topic, type Topics } from "../lib/api";

export const CHANNEL_COLORS: Record<string, string> = { web: "#257de0", email: "#f47230", sms: "#00b894" };
const CHANNELS = ["web", "email", "sms"] as const;
const SINGLE_SERIES = "#257de0";

const pct = (x: number) => `${(x * 100).toFixed(1)}%`;
const usd = (x: number) => `$${x.toFixed(x < 1 ? 3 : 2)}`;
const secs = (ms: number) => `${(ms / 1000).toFixed(1)}s`;

function isoDay(d: Date): string {
  return d.toISOString().slice(0, 10);
}

export function lastDays(days: number, today = new Date()): { start: string; end: string } {
  const end = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate()));
  const start = new Date(end);
  start.setUTCDate(end.getUTCDate() - (days - 1));
  return { start: isoDay(start), end: isoDay(end) };
}

// ---------------------------------------------------------------- tiles

function Tile({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-lg border border-stone-200 bg-white px-4 py-3">
      <div className="text-xs text-stone-500">{label}</div>
      <div className="text-2xl font-semibold tabular-nums text-stone-900">{value}</div>
      {hint && <div className="text-xs text-stone-500">{hint}</div>}
    </div>
  );
}

export function KpiTiles({ summary }: { summary: InsightsSummary }) {
  const t = summary.totals;
  return (
    <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6" data-testid="kpis">
      <Tile label="Automated resolution" value={pct(t.automated_resolution_rate)} hint="resolved, no human" />
      <Tile label="Resolution" value={pct(t.resolution_rate)} hint="including teammates" />
      <Tile label="Escalation" value={pct(t.escalation_rate)} hint="handed to a human" />
      <Tile label="Avg turns" value={t.avg_turns.toFixed(1)} hint="customer messages" />
      <Tile label="p95 latency" value={secs(t.p95_latency_ms)} hint="per agent turn" />
      <Tile label="Cost / conversation" value={usd(t.cost_per_conversation_usd)} hint={`${usd(t.total_cost_usd)} total`} />
    </div>
  );
}

// ---------------------------------------------------------------- conversations per day

const W = 720;
const H = 220;
const PAD = { top: 12, right: 8, bottom: 28, left: 32 };
const GAP = 2; // surface gap between stacked segments

/** A bar segment with only its top corners rounded (data end), square at the baseline. */
function topRounded(x: number, y: number, w: number, h: number, r: number): string {
  const rr = Math.min(r, h, w / 2);
  return `M${x},${y + h} V${y + rr} Q${x},${y} ${x + rr},${y} H${x + w - rr} Q${x + w},${y} ${x + w},${y + rr} V${y + h} Z`;
}

function niceMax(n: number): number {
  if (n <= 5) return 5;
  const step = 10 ** Math.floor(Math.log10(n));
  return Math.ceil(n / step) * step;
}

export function DailyChart({ days }: { days: DayCount[] }) {
  const [hover, setHover] = useState<number | null>(null);
  const [table, setTable] = useState(false);
  const max = niceMax(Math.max(1, ...days.map((d) => d.total)));
  const plotW = W - PAD.left - PAD.right;
  const plotH = H - PAD.top - PAD.bottom;
  const slot = plotW / Math.max(days.length, 1);
  const barW = Math.min(24, slot * 0.6);
  const y = (v: number) => (v / max) * plotH;
  const labelEvery = Math.ceil(days.length / 10);
  const hovered = hover === null ? null : days[hover];

  return (
    <section className="rounded-lg border border-stone-200 bg-white p-4">
      <div className="mb-2 flex items-center gap-4">
        <h3 className="text-sm font-semibold text-stone-800">Conversations per day</h3>
        <ul className="flex gap-3 text-xs text-stone-600" aria-label="Legend">
          {CHANNELS.map((c) => (
            <li key={c} className="flex items-center gap-1">
              <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: CHANNEL_COLORS[c] }} />
              {c === "sms" ? "SMS" : c[0].toUpperCase() + c.slice(1)}
            </li>
          ))}
        </ul>
        <button type="button" onClick={() => setTable((v) => !v)} className="ml-auto text-xs text-nw-700 underline">
          {table ? "Show chart" : "Show table"}
        </button>
      </div>
      {table ? (
        <table className="w-full text-sm" data-testid="daily-table">
          <thead className="text-left text-xs text-stone-500">
            <tr>
              <th className="py-1">Date</th>
              {CHANNELS.map((c) => (
                <th key={c} className="text-right">{c}</th>
              ))}
              <th className="text-right">Total</th>
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {days.map((d) => (
              <tr key={d.date} className="border-t border-stone-100">
                <td className="py-0.5">{d.date}</td>
                {CHANNELS.map((c) => (
                  <td key={c} className="text-right">{d.by_channel[c] ?? 0}</td>
                ))}
                <td className="text-right font-medium">{d.total}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <div className="relative">
          <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label="Conversations per day by channel" data-testid="daily-chart">
            {[0, 0.5, 1].map((f) => (
              <g key={f}>
                <line x1={PAD.left} x2={W - PAD.right} y1={PAD.top + plotH - f * plotH} y2={PAD.top + plotH - f * plotH} stroke="#e7e5e4" />
                <text x={PAD.left - 6} y={PAD.top + plotH - f * plotH + 4} textAnchor="end" fontSize="10" fill="#666666">
                  {Math.round(max * f)}
                </text>
              </g>
            ))}
            {days.map((d, i) => {
              const x = PAD.left + i * slot + (slot - barW) / 2;
              let base = PAD.top + plotH;
              const parts = CHANNELS.filter((c) => (d.by_channel[c] ?? 0) > 0);
              return (
                <g key={d.date}>
                  {parts.map((c, j) => {
                    const h = Math.max(y(d.by_channel[c] ?? 0) - (j > 0 ? GAP : 0), 1);
                    base -= h + (j > 0 ? GAP : 0);
                    const top = j === parts.length - 1;
                    return top ? (
                      <path key={c} d={topRounded(x, base, barW, h, 4)} fill={CHANNEL_COLORS[c]} />
                    ) : (
                      <rect key={c} x={x} y={base} width={barW} height={h} fill={CHANNEL_COLORS[c]} />
                    );
                  })}
                  {i % labelEvery === 0 && (
                    <text x={x + barW / 2} y={H - 10} textAnchor="middle" fontSize="10" fill="#666666">
                      {d.date.slice(5)}
                    </text>
                  )}
                  {/* Hit target: the whole day column, bigger than the bar. */}
                  <rect
                    x={PAD.left + i * slot}
                    y={PAD.top}
                    width={slot}
                    height={plotH}
                    fill="transparent"
                    onMouseEnter={() => setHover(i)}
                    onMouseLeave={() => setHover(null)}
                    data-testid={`day-${d.date}`}
                  />
                </g>
              );
            })}
          </svg>
          {hovered && hover !== null && (
            <div
              className="pointer-events-none absolute top-0 rounded border border-stone-200 bg-white px-2 py-1 text-xs shadow"
              style={{ left: `${((PAD.left + (hover + 0.5) * slot) / W) * 100}%`, transform: "translateX(-50%)" }}
              role="tooltip"
            >
              <div className="font-medium">{hovered.date}: {hovered.total}</div>
              {CHANNELS.map((c) => (
                <div key={c} className="flex items-center gap-1 text-stone-600">
                  <span className="inline-block h-2 w-2 rounded-sm" style={{ background: CHANNEL_COLORS[c] }} />
                  {c} {hovered.by_channel[c] ?? 0}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- ranked bars

export function RankedBars({ title, items, empty }: { title: string; items: Count[]; empty: string }) {
  const max = Math.max(1, ...items.map((i) => i.count));
  return (
    <section className="rounded-lg border border-stone-200 bg-white p-4">
      <h3 className="mb-2 text-sm font-semibold text-stone-800">{title}</h3>
      {items.length === 0 ? (
        <p className="text-sm text-stone-500">{empty}</p>
      ) : (
        <ul className="space-y-1.5">
          {items.map((item) => (
            <li key={item.reason} className="grid grid-cols-[minmax(0,12rem)_1fr_2.5rem] items-center gap-2 text-xs" title={`${item.reason}: ${item.count}`}>
              <span className="truncate font-mono text-stone-700">{item.reason}</span>
              <span className="h-3 rounded-r" style={{ width: `${(item.count / max) * 100}%`, background: SINGLE_SERIES }} />
              <span className="text-right tabular-nums text-stone-700">{item.count}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- tables

export function AopTable({ rows }: { rows: AopRow[] }) {
  return (
    <section className="rounded-lg border border-stone-200 bg-white p-4">
      <h3 className="mb-2 text-sm font-semibold text-stone-800">By procedure</h3>
      <table className="w-full text-sm" data-testid="aop-table">
        <thead className="text-left text-xs text-stone-500">
          <tr>
            <th className="py-1">Procedure</th>
            <th className="text-right">Conversations</th>
            <th className="text-right">Automated</th>
            <th className="text-right">Resolved</th>
            <th className="text-right">Escalated</th>
            <th className="text-right">Avg turns</th>
            <th className="text-right">Flags</th>
          </tr>
        </thead>
        <tbody className="tabular-nums">
          {rows.map((r) => (
            <tr key={r.aop} className="border-t border-stone-100">
              <td className="py-1 font-mono text-xs">{r.aop}</td>
              <td className="text-right">{r.conversations}</td>
              <td className="text-right">{pct(r.automated_resolution_rate)}</td>
              <td className="text-right">{pct(r.resolution_rate)}</td>
              <td className="text-right">{pct(r.escalation_rate)}</td>
              <td className="text-right">{r.avg_turns.toFixed(1)}</td>
              <td className="text-right">{r.flags}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

export function TopicsTable({ topics }: { topics: Topics }) {
  if (topics.run_id === null)
    return (
      <section className="rounded-lg border border-stone-200 bg-white p-4 text-sm text-stone-500">
        No topics yet. Run <code>uv run baton-watchtower topics</code> (the traffic generator runs it too).
      </section>
    );
  return (
    <section className="rounded-lg border border-stone-200 bg-white p-4">
      <h3 className="mb-2 text-sm font-semibold text-stone-800">
        Topics <span className="font-normal text-stone-500">({topics.clustered} conversations in range)</span>
      </h3>
      <table className="w-full table-fixed text-sm" data-testid="topics-table">
        <colgroup>
          <col />
          <col className="w-28" />
          <col className="w-24" />
          <col className="w-24" />
          <col className="w-72" />
        </colgroup>
        <thead className="text-left text-xs text-stone-500">
          <tr>
            <th className="py-1">Topic</th>
            <th className="text-right">Conversations</th>
            <th className="text-right">Resolved</th>
            <th className="text-right">Escalated</th>
            <th className="pl-4">Procedures</th>
          </tr>
        </thead>
        <tbody>
          {topics.topics.map((t: Topic) => (
            <tr key={t.cluster} className="border-t border-stone-100 align-top">
              <td className="py-1">
                <div className="flex items-center gap-2">
                  <span className="font-medium text-stone-800">{t.label}</span>
                  {t.new_aop_candidate && (
                    <span className="rounded bg-amber-100 px-1.5 text-[11px] font-medium text-amber-900" title="Most of these matched no procedure">
                      New AOP candidate
                    </span>
                  )}
                </div>
                {t.examples[0] && <div className="truncate text-xs text-stone-500" title={t.examples.join("\n")}>“{t.examples[0]}”</div>}
              </td>
              <td className="text-right tabular-nums">{t.conversations}</td>
              <td className="text-right tabular-nums">{pct(t.resolution_rate)}</td>
              <td className="text-right tabular-nums">{pct(t.escalation_rate)}</td>
              <td className="pl-4 font-mono text-xs text-stone-600">{t.top_aops.map((a) => `${a.reason} ${a.count}`).join(", ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

// ---------------------------------------------------------------- page

export function Insights() {
  const [range, setRange] = useState(() => lastDays(30));
  const [summary, setSummary] = useState<InsightsSummary | null>(null);
  const [topics, setTopics] = useState<Topics | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    const q = new URLSearchParams(range).toString();
    try {
      const [s, t] = await Promise.all([api<InsightsSummary>(`/insights/summary?${q}`), api<Topics>(`/insights/topics?${q}`)]);
      setSummary(s);
      setTopics(t);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [range]);

  useEffect(() => void load(), [load]);

  return (
    <div className="space-y-4 p-4">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        {[7, 14, 30].map((n) => (
          <button key={n} type="button" onClick={() => setRange(lastDays(n))} className="rounded border border-stone-300 bg-white px-2 py-0.5 hover:bg-stone-50">
            Last {n} days
          </button>
        ))}
        <label className="ml-2 flex items-center gap-1">
          From
          <input type="date" value={range.start} max={range.end} onChange={(e) => e.target.value && setRange((r) => ({ ...r, start: e.target.value }))} className="rounded border px-1" aria-label="Start date" />
        </label>
        <label className="flex items-center gap-1">
          to
          <input type="date" value={range.end} min={range.start} onChange={(e) => e.target.value && setRange((r) => ({ ...r, end: e.target.value }))} className="rounded border px-1" aria-label="End date" />
        </label>
        <span className="text-xs text-stone-500">UTC</span>
      </div>
      {error && <p className="text-sm text-red-700">{error}</p>}
      {summary && (
        <>
          <KpiTiles summary={summary} />
          <p className="text-xs text-stone-500">{summary.totals.conversations} conversations created in this range.</p>
          <DailyChart days={summary.by_day} />
          <div className="grid gap-4 lg:grid-cols-2">
            <RankedBars title="Top escalation reasons" items={summary.escalation_reasons} empty="No escalations in this range." />
            <RankedBars
              title={`Watchtower flags (${summary.flags.open} open of ${summary.flags.total})`}
              items={summary.flags.by_rule.map((r) => ({ reason: `${r.rule_id} · ${r.severity}`, count: r.count }))}
              empty="No flags in this range."
            />
          </div>
          <AopTable rows={summary.per_aop} />
        </>
      )}
      {topics && <TopicsTable topics={topics} />}
    </div>
  );
}
