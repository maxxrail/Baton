// Watchtower review queue: every flag a rule raised on a scored conversation. Open one to see
// why it fired (the rule's evidence and the scorers' rationales), read the conversation and its
// traces, then mark it a confirmed issue or a false positive with a note. A confirmed flag can
// be exported as a draft simulation scenario, so the issue becomes a regression test.

import { useCallback, useEffect, useState } from "react";
import {
  api,
  post,
  type ConversationDetail,
  type ExportOut,
  type FlagDetail,
  type FlagItem,
  type FlagStatus,
  type RubricReason,
  type ScoreOut,
  type Severity,
  type Trace,
} from "../lib/api";
import { TracePanel } from "./TracePanel";

const SEVERITY_STYLE: Record<Severity, string> = {
  high: "bg-red-100 text-red-800",
  medium: "bg-amber-100 text-amber-900",
  low: "bg-stone-100 text-stone-700",
};
const STATUS_LABEL: Record<FlagStatus, string> = { open: "Open", confirmed: "Confirmed issue", false_positive: "False positive" };
const RUBRIC_FIELDS = ["resolution", "policy_adherence", "tone", "grounding", "sentiment_start", "sentiment_end"] as const;
const FACT_FIELDS = ["turns", "guardrail_blocks", "tool_errors", "tools_called", "escalation_category", "repeated_customer", "time_to_resolution_s"];
const FACT_LABELS: Record<string, string> = { time_to_resolution_s: "time to resolution" };

export function SeverityBadge({ severity }: { severity: Severity }) {
  return <span className={`rounded px-1.5 text-[11px] font-medium ${SEVERITY_STYLE[severity]}`}>{severity}</span>;
}

export function FlagList({ flags, selected, onSelect }: { flags: FlagItem[]; selected: number | null; onSelect: (id: number) => void }) {
  if (!flags.length)
    return (
      <p className="p-3 text-sm text-stone-500">
        No flags here. Conversations are scored when they resolve, escalate or go idle; for demo data run{" "}
        <code>uv run python -m scripts.generate_traffic</code>.
      </p>
    );
  return (
    <ul className="divide-y divide-stone-100" data-testid="flag-list">
      {flags.map((f) => (
        <li key={f.id}>
          <button type="button" onClick={() => onSelect(f.id)} className={`w-full px-3 py-2 text-left text-sm ${selected === f.id ? "bg-nw-50" : "hover:bg-stone-50"}`}>
            <div className="flex items-center gap-2">
              <SeverityBadge severity={f.severity} />
              <span className="font-mono text-xs text-stone-800">{f.rule_id}</span>
              <span className="ml-auto text-xs text-stone-500">{f.status === "open" ? f.channel : STATUS_LABEL[f.status]}</span>
            </div>
            <div className="truncate text-xs text-stone-600">{f.preview ?? f.summary}</div>
          </button>
        </li>
      ))}
    </ul>
  );
}

export function duration(seconds: number): string {
  if (seconds < 90) return `${Math.round(seconds)}s`;
  if (seconds < 5400) return `${Math.round(seconds / 60)}m`;
  return `${(seconds / 3600).toFixed(1)}h`;
}

function fmt(value: unknown, key = ""): string {
  if (value === null || value === undefined) return "-";
  if (key.endsWith("_s") && typeof value === "number") return duration(value);
  if (Array.isArray(value)) return value.length ? value.join(", ") : "none";
  return String(value);
}

export function Scores({ scores }: { scores: ScoreOut[] }) {
  const rubric = scores.find((s) => s.scorer === "rubric");
  const facts = scores.find((s) => s.scorer === "deterministic");
  const reasons = (rubric?.result.reasons ?? {}) as Record<string, RubricReason>;
  return (
    <div className="space-y-3">
      <div>
        <h4 className="text-xs font-semibold uppercase tracking-wide text-stone-500">LLM rubric</h4>
        {!rubric && <p className="text-sm text-stone-500">Not scored by the rubric (no model configured).</p>}
        {rubric?.error && <p className="text-sm text-red-700">Rubric failed: {rubric.error}</p>}
        {rubric && !rubric.error && (
          <dl className="space-y-1 text-sm" data-testid="rubric">
            {RUBRIC_FIELDS.map((k) => (
              <div key={k} className="grid grid-cols-[9rem_4rem_1fr] gap-2">
                <dt className="text-stone-600">{k.replace("_", " ")}</dt>
                <dd className="font-medium tabular-nums">{fmt(rubric.result[k])}</dd>
                <dd className="text-xs text-stone-600">{reasons[k]?.rationale}</dd>
              </div>
            ))}
            <p className="text-[11px] text-stone-400">{rubric.scorer_version}</p>
          </dl>
        )}
      </div>
      {facts && (
        <div>
          <h4 className="text-xs font-semibold uppercase tracking-wide text-stone-500">Facts</h4>
          <dl className="grid grid-cols-2 gap-x-4 text-sm">
            {FACT_FIELDS.map((k) => (
              <div key={k} className="flex justify-between gap-2 border-b border-stone-100 py-0.5">
                <dt className="text-stone-600">{FACT_LABELS[k] ?? k.replaceAll("_", " ")}</dt>
                <dd className="tabular-nums">{fmt(facts.result[k], k)}</dd>
              </div>
            ))}
          </dl>
        </div>
      )}
    </div>
  );
}

function Transcript({ detail }: { detail: ConversationDetail }) {
  const label: Record<string, string> = { customer: "Customer", agent: "AI agent", human_agent: "Teammate", system: "System" };
  return (
    <ol className="space-y-1.5" data-testid="transcript">
      {detail.messages.map((m) => (
        <li key={m.id} className={`rounded border px-2 py-1 text-sm ${m.role === "customer" ? "border-stone-200 bg-white" : "border-nw-100 bg-nw-50"}`}>
          <span className="mr-2 text-xs font-medium text-stone-500">{label[m.role] ?? m.role}</span>
          <span className="whitespace-pre-wrap">{m.content}</span>
        </li>
      ))}
    </ol>
  );
}

export function FlagReview({ flag, onReviewed }: { flag: FlagDetail; onReviewed: () => void }) {
  const [note, setNote] = useState(flag.note ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [exported, setExported] = useState<ExportOut | null>(null);
  useEffect(() => {
    setNote(flag.note ?? "");
    setExported(null);
    setError(null);
  }, [flag.id, flag.note]);

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };
  const review = (status: FlagStatus) =>
    run(async () => {
      await post(`/watchtower/flags/${flag.id}`, { status, note });
      onReviewed();
    });
  const exportIt = () =>
    run(async () => {
      setExported(await post<ExportOut>(`/watchtower/flags/${flag.id}/export`));
      onReviewed();
    });

  return (
    <div className="space-y-2 rounded border border-stone-200 bg-white p-3" data-testid="review">
      <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} placeholder="Note: what's wrong, or why it's fine" className="w-full rounded border px-2 py-1 text-sm" aria-label="Review note" />
      <div className="flex flex-wrap gap-2">
        <button type="button" disabled={busy} onClick={() => void review("confirmed")} className="rounded bg-red-700 px-2 py-1 text-sm text-white disabled:opacity-40">
          Confirm issue
        </button>
        <button type="button" disabled={busy} onClick={() => void review("false_positive")} className="rounded border border-stone-300 px-2 py-1 text-sm disabled:opacity-40">
          False positive
        </button>
        {flag.status !== "open" && (
          <button type="button" disabled={busy} onClick={() => void review("open")} className="rounded px-2 py-1 text-sm text-stone-600 underline disabled:opacity-40">
            Reopen
          </button>
        )}
        <button
          type="button"
          disabled={busy || flag.status !== "confirmed"}
          onClick={() => void exportIt()}
          title={flag.status === "confirmed" ? "Write a draft scenario to evals/sims/generated/" : "Confirm the issue first"}
          className="ml-auto rounded bg-nw-700 px-2 py-1 text-sm text-white disabled:opacity-40"
        >
          Export as simulation
        </button>
      </div>
      {flag.reviewed_by && (
        <p className="text-xs text-stone-500">
          {STATUS_LABEL[flag.status]} by {flag.reviewed_by}
          {flag.exported_to ? ` · exported to ${flag.exported_to}` : ""}
        </p>
      )}
      {error && <p className="text-sm text-red-700">{error}</p>}
      {exported && (
        <div>
          <p className="text-xs text-stone-600">
            Wrote <code>{exported.path}</code> ({exported.scenario_id}). Review it, then move it into <code>evals/sims/</code>.
          </p>
          <pre className="mt-1 max-h-48 overflow-auto rounded bg-stone-900 p-2 text-[11px] text-stone-100">{exported.yaml}</pre>
        </div>
      )}
    </div>
  );
}

export function Watchtower() {
  const [status, setStatus] = useState<FlagStatus | "">("open");
  const [severity, setSeverity] = useState<Severity | "">("");
  const [flags, setFlags] = useState<FlagItem[]>([]);
  const [selected, setSelected] = useState<number | null>(null);
  const [flag, setFlag] = useState<FlagDetail | null>(null);
  const [convo, setConvo] = useState<ConversationDetail | null>(null);
  const [traces, setTraces] = useState<Trace[]>([]);
  const [view, setView] = useState<"messages" | "traces">("messages");

  const loadList = useCallback(async () => {
    const q = new URLSearchParams();
    if (status) q.set("status", status);
    if (severity) q.set("severity", severity);
    setFlags(await api<FlagItem[]>(`/watchtower/flags?${q}`));
  }, [status, severity]);

  const loadFlag = useCallback(async (id: number) => {
    const f = await api<FlagDetail>(`/watchtower/flags/${id}`);
    setFlag(f);
    const [c, t] = await Promise.all([
      api<ConversationDetail>(`/conversations/${f.conversation_id}`),
      api<Trace[]>(`/conversations/${f.conversation_id}/traces`),
    ]);
    setConvo(c);
    setTraces(t);
  }, []);

  useEffect(() => void loadList(), [loadList]);
  useEffect(() => {
    setFlag(null);
    setConvo(null);
    if (selected !== null) void loadFlag(selected);
  }, [selected, loadFlag]);

  return (
    <div className="grid h-[calc(100vh-56px)] grid-cols-[340px_1fr]">
      <aside className="flex min-h-0 flex-col border-r border-stone-200 bg-white">
        <div className="flex gap-2 border-b border-stone-200 p-2 text-sm">
          <select value={status} onChange={(e) => setStatus(e.target.value as FlagStatus | "")} className="rounded border px-1 py-0.5" aria-label="Flag status">
            <option value="open">Open</option>
            <option value="confirmed">Confirmed</option>
            <option value="false_positive">False positive</option>
            <option value="">All</option>
          </select>
          <select value={severity} onChange={(e) => setSeverity(e.target.value as Severity | "")} className="rounded border px-1 py-0.5" aria-label="Severity">
            <option value="">All severities</option>
            <option value="high">High</option>
            <option value="medium">Medium</option>
            <option value="low">Low</option>
          </select>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto">
          <FlagList flags={flags} selected={selected} onSelect={setSelected} />
        </div>
      </aside>
      <main className="overflow-y-auto p-4">
        {!flag && <p className="text-sm text-stone-500">Pick a flag to review it.</p>}
        {flag && (
          <div className="grid gap-4 xl:grid-cols-2">
            <div className="space-y-3">
              <header>
                <div className="flex items-center gap-2">
                  <SeverityBadge severity={flag.severity} />
                  <h2 className="font-mono text-sm font-semibold">{flag.rule_id}</h2>
                  <span className="text-xs text-stone-500">{STATUS_LABEL[flag.status]}</span>
                </div>
                <p className="text-sm text-stone-700">{flag.summary}</p>
                <p className="font-mono text-xs text-stone-500">
                  {Object.entries(flag.evidence).map(([k, v]) => `${k} = ${fmt(v)}`).join(" · ")}
                </p>
                {flag.other_flags.length > 0 && (
                  <p className="text-xs text-stone-500">Also flagged: {flag.other_flags.map((o) => o.rule_id).join(", ")}</p>
                )}
              </header>
              <FlagReview flag={flag} onReviewed={() => void Promise.all([loadList(), loadFlag(flag.id)])} />
              <Scores scores={flag.scores} />
            </div>
            <div className="space-y-2">
              <div className="flex gap-3 text-sm">
                {(["messages", "traces"] as const).map((v) => (
                  <button key={v} type="button" onClick={() => setView(v)} className={view === v ? "font-semibold underline" : "text-stone-500"}>
                    {v === "messages" ? "Conversation" : "Traces"}
                  </button>
                ))}
                <span className="ml-auto font-mono text-xs text-stone-400">{flag.conversation_id}</span>
              </div>
              {convo && view === "messages" && <Transcript detail={convo} />}
              {view === "traces" && <TracePanel traces={traces} />}
            </div>
          </div>
        )}
      </main>
    </div>
  );
}
