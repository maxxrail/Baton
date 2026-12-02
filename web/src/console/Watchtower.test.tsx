import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, vi } from "vitest";
import type { FlagDetail } from "../lib/api";
import { duration, FlagList, FlagReview, Scores } from "./Watchtower";

const flag: FlagDetail = {
  id: 7,
  conversation_id: "c1",
  rule_id: "policy_violation",
  severity: "high",
  summary: "The agent may have broken a procedure policy.",
  evidence: { "rubric.policy_adherence": 2 },
  status: "open",
  note: null,
  reviewed_by: null,
  reviewed_at: null,
  exported_to: null,
  created_at: "2026-11-30T10:00:00Z",
  channel: "web",
  conversation_status: "resolved",
  preview: "my mug came cracked",
  scores: [
    {
      scorer: "rubric",
      scorer_version: "watchtower_rubric@abcd1234:claude-sonnet-5-5",
      through_message_id: 9,
      error: null,
      created_at: "2026-11-30T10:00:00Z",
      result: {
        resolution: "resolved",
        policy_adherence: 2,
        tone: 4,
        grounding: null,
        sentiment_start: "negative",
        sentiment_end: "neutral",
        reasons: { policy_adherence: { rationale: "turn 3: refunded before the return was created", turns: [3] } },
      },
    },
    {
      scorer: "deterministic",
      scorer_version: "facts@1",
      through_message_id: 9,
      error: null,
      created_at: "2026-11-30T10:00:00Z",
      result: { turns: 4, guardrail_blocks: 0, tool_errors: 0, tools_called: ["verify_customer", "create_refund"] },
    },
  ],
  other_flags: [],
};

afterEach(() => vi.restoreAllMocks());

describe("Watchtower", () => {
  it("lists flags with severity and a preview", () => {
    const onSelect = vi.fn();
    render(<FlagList flags={[flag]} selected={null} onSelect={onSelect} />);
    expect(screen.getByText("high")).toBeTruthy();
    fireEvent.click(screen.getByText("my mug came cracked"));
    expect(onSelect).toHaveBeenCalledWith(7);
  });

  it("shows the rubric scores with their rationales and the facts", () => {
    render(<Scores scores={flag.scores} />);
    expect(screen.getByText("turn 3: refunded before the return was created")).toBeTruthy();
    expect(screen.getByText("verify_customer, create_refund")).toBeTruthy();
    expect(screen.getByText("watchtower_rubric@abcd1234:claude-sonnet-5-5")).toBeTruthy();
  });

  it("says when the rubric failed instead of showing scores", () => {
    render(<Scores scores={[{ ...flag.scores[0], error: "malformed scores", result: {} }]} />);
    expect(screen.getByText("Rubric failed: malformed scores")).toBeTruthy();
  });

  it("export is only possible once the issue is confirmed", () => {
    render(<FlagReview flag={flag} onReviewed={() => undefined} />);
    const exportButton = screen.getByText("Export as simulation") as HTMLButtonElement;
    expect(exportButton.disabled).toBe(true);
  });

  it("confirms with a note, then exports and shows the written YAML", async () => {
    const calls: [string, unknown][] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      calls.push([url, init?.body ? JSON.parse(String(init.body)) : undefined]);
      const body = url.endsWith("/export")
        ? { path: "evals/sims/generated/watchtower-flag-7.yaml", scenario_id: "wt_policy_violation_7", yaml: "scenarios: []" }
        : { ...flag, status: "confirmed" };
      return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
    });
    const onReviewed = vi.fn();
    const { rerender } = render(<FlagReview flag={flag} onReviewed={onReviewed} />);
    fireEvent.change(screen.getByLabelText("Review note"), { target: { value: "refund before return" } });
    fireEvent.click(screen.getByText("Confirm issue"));
    await waitFor(() => expect(onReviewed).toHaveBeenCalledTimes(1));
    expect(calls[0]).toEqual(["/watchtower/flags/7", { status: "confirmed", note: "refund before return" }]);

    rerender(<FlagReview flag={{ ...flag, status: "confirmed", note: "refund before return", reviewed_by: "sam" }} onReviewed={onReviewed} />);
    fireEvent.click(screen.getByText("Export as simulation"));
    await waitFor(() => expect(screen.getByText("scenarios: []")).toBeTruthy());
    expect(calls[1][0]).toBe("/watchtower/flags/7/export");
    expect(screen.getByText("Confirmed issue by sam")).toBeTruthy();
  });

  it("formats durations for people", () => {
    expect(duration(42)).toBe("42s");
    expect(duration(3146)).toBe("52m");
    expect(duration(7200)).toBe("2.0h");
  });
});
