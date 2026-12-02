// Typed access to the Baton API. Everything goes through Vite's proxy (same origin), so
// cookies (console login) and WebSockets work without CORS.

export type Role = "customer" | "agent" | "human_agent" | "system";
export type Status = "open" | "escalated" | "resolved";
export type Channel = "web" | "email" | "sms" | "cli";

export interface Citation {
  article_id: string;
  title: string;
  url: string;
}

/** A customer-visible message, `body` already formatted for the web (markdown). */
export interface ChatMessage {
  id: number | string | null;
  role: Role;
  body: string;
  citations: Citation[];
  created_at?: string;
}

export interface Transcript {
  id: string;
  status: Status;
  messages: ChatMessage[];
}

export interface ChatReply {
  text: string;
  body: string;
  status: Status;
  replied: boolean;
  message_id: number | null;
  citations: Citation[];
}

/** What the server pushes on /ws/chat/{id}. */
export type ChatEvent =
  | { type: "typing"; activity: string }
  | { type: "message"; message: ChatMessage }
  | { type: "status"; status: Status; note?: string }
  | { type: "error"; code: string; message: string };

// ---------------------------------------------------------------- console types

export interface InboxItem {
  id: string;
  channel: Channel;
  status: Status;
  contact: string | null;
  subject: string | null;
  customer_ref: string | null;
  aop_ref: string | null;
  assignee: string | null;
  escalation_reason: string | null;
  last_role: Role | null;
  last_message: string | null;
  message_count: number;
  updated_at: string;
}

export interface HandoffSummary {
  customer: string;
  intent: string;
  tried: string[];
  needed: string;
  reason: string;
  generated_by: "llm" | "fallback";
}

export interface ConversationState {
  status: Status;
  channel: Channel;
  verified: boolean;
  customer_ref: string | null;
  customer_name: string | null;
  aop_id: string | null;
  aop_version: number | null;
  current_step: number | null;
  escalation_reason: string | null;
  handoff: HandoffSummary | null;
  assignee: string | null;
  turn_count: number;
}

export interface StoredMessage {
  id: number;
  role: Role;
  content: string;
  meta: Record<string, unknown> | null;
  created_at: string;
}

export interface ConversationDetail {
  id: string;
  channel: Channel;
  status: Status;
  contact: string | null;
  subject: string | null;
  state: ConversationState;
  messages: StoredMessage[];
}

export interface GuardrailDecision {
  guardrail: string;
  action: "allow" | "block" | "rewrite" | "escalate";
  reason: string;
  tool?: string | null;
}

export interface ToolCallTrace {
  name: string;
  args: Record<string, unknown>;
  ok: boolean;
  result: Record<string, unknown> | null;
  error_code: string | null;
  blocked_by: string | null;
  source: "agent" | "guardrail";
  latency_ms: number;
}

export interface LLMCallTrace {
  purpose: string;
  model: string;
  input_tokens: number;
  output_tokens: number;
  latency_ms: number;
  stop_reason: string;
  error: string | null;
}

export interface TracePayload {
  turn: number;
  channel: string;
  aop_ref: string | null;
  step_before: number | null;
  step_after: number | null;
  prompt_versions: Record<string, string>;
  route: { aop_id: string | null; candidates?: string[]; rationale?: string } | null;
  llm_calls: LLMCallTrace[];
  tool_calls: ToolCallTrace[];
  guardrails: GuardrailDecision[];
  knowledge_searches?: { query: string; covered: boolean; articles: string[] }[];
  grounding?: { action: string; reason: string }[];
  citations?: string[];
  input_tokens: number;
  output_tokens: number;
  latency_ms: number;
  status: Status;
  escalation_reason: string | null;
  reply_source: string;
  rejected_replies: string[];
  error: string | null;
}

export interface Trace {
  id: string;
  message_id: number | null;
  created_at: string;
  payload: TracePayload;
}

export interface Diagnostic {
  level: "error" | "warning";
  aop_id: string;
  step: number | null;
  code: string;
  message: string;
}

export interface AopSummary {
  id: string;
  name: string;
  version: number;
  ref: string;
  requires_verification: boolean;
  triggers: string[];
  step_count: number;
}

export interface AopDetail {
  ref: string;
  mermaid: string;
  aop: {
    id: string;
    name: string;
    policies: string[];
    steps: { number: number; text: string; allowed_tools: string[] }[];
  };
}

// ---------------------------------------------------------------- client

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && !headers.has("content-type")) headers.set("content-type", "application/json");
  const resp = await fetch(path, { credentials: "same-origin", ...init, headers });
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const body = (await resp.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      /* not JSON */
    }
    throw new ApiError(resp.status, detail);
  }
  if (resp.status === 204) return undefined as T;
  return (await resp.json()) as T;
}

export const post = <T>(path: string, body?: unknown) =>
  api<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

export function socketUrl(path: string): string {
  const scheme = window.location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${window.location.host}${path}`;
}

// ---------------------------------------------------------------- simulations (Part 05)

export interface SimTotals {
  scenarios: number;
  conversations: number;
  pass_rate: number;
  pass_k_rate: number;
  mean_turns: number;
  tool_error_rate: number;
  escalation_rate: number;
  p50_latency_ms: number;
  p95_latency_ms: number;
  mean_tokens: number;
  mean_cost_usd: number;
  sim_cost_usd: number;
}

export interface SimRunSummary {
  id: string;
  created_at: string;
  mode: "live" | "scripted";
  suite: string;
  filter: string | null;
  models: Record<string, string>;
  totals: SimTotals;
}

export interface SimScenario {
  scenario_id: string;
  aop: string;
  tags: string[];
  description: string | null;
  runs: number;
  passed_runs: number;
  pass_rate: number;
  pass_k: boolean;
  mean_turns: number;
  escalation_rate: number;
  p50_latency_ms: number;
  p95_latency_ms: number;
  mean_cost_usd: number;
  failed_criteria: Record<string, number>;
}

export interface SimRunDetail extends SimRunSummary {
  scenarios: SimScenario[];
  git_sha: string | null;
  aop_bundle_hash: string;
}

export interface RerunState {
  state: "idle" | "running" | "done" | "failed";
  scenario_id: string | null;
  started_by: string | null;
  started_at: string | null;
  run_id: string | null;
  error: string | null;
}

// ---------------------------------------------------------------- watchtower + insights (Part 06)

export type FlagStatus = "open" | "confirmed" | "false_positive";
export type Severity = "low" | "medium" | "high";

export interface FlagItem {
  id: number;
  conversation_id: string;
  rule_id: string;
  severity: Severity;
  summary: string;
  evidence: Record<string, unknown>;
  status: FlagStatus;
  note: string | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
  exported_to: string | null;
  created_at: string;
  channel: Channel;
  conversation_status: Status;
  preview: string | null;
}

export interface ScoreOut {
  scorer: "deterministic" | "rubric";
  scorer_version: string;
  through_message_id: number;
  result: Record<string, unknown>;
  error: string | null;
  created_at: string;
}

export interface FlagDetail extends FlagItem {
  scores: ScoreOut[];
  other_flags: FlagItem[];
}

export interface ExportOut {
  path: string;
  scenario_id: string;
  yaml: string;
}

export interface RubricReason {
  rationale: string;
  turns: number[];
}

export interface InsightsTotals {
  conversations: number;
  automated_resolution_rate: number;
  resolution_rate: number;
  escalation_rate: number;
  avg_turns: number;
  p95_latency_ms: number;
  cost_per_conversation_usd: number;
  total_cost_usd: number;
}

export interface DayCount {
  date: string;
  total: number;
  by_channel: Record<string, number>;
}

export interface Count {
  reason: string;
  count: number;
}

export interface AopRow {
  aop: string;
  conversations: number;
  automated_resolution_rate: number;
  resolution_rate: number;
  escalation_rate: number;
  avg_turns: number;
  flags: number;
}

export interface InsightsSummary {
  range: { start: string; end: string };
  totals: InsightsTotals;
  by_day: DayCount[];
  escalation_reasons: Count[];
  per_aop: AopRow[];
  flags: {
    total: number;
    open: number;
    confirmed: number;
    false_positive: number;
    by_rule: { rule_id: string; severity: Severity; count: number; open: number }[];
  };
}

export interface Topic {
  cluster: number;
  label: string;
  description: string;
  named_by: string;
  keywords: string[];
  examples: string[];
  conversations: number;
  resolution_rate: number;
  escalation_rate: number;
  automated_resolution_rate: number;
  top_aops: Count[];
  unrouted_share: number;
  new_aop_candidate: boolean;
}

export interface Topics {
  range: { start: string; end: string };
  run_id: number | null;
  run_created_at: string | null;
  clustered: number;
  topics: Topic[];
}
