import { fireEvent, render, screen, within } from "@testing-library/react";
import type { InsightsSummary, Topics } from "../lib/api";
import { tabFromPath } from "./Console";
import { AopTable, CHANNEL_COLORS, DailyChart, KpiTiles, lastDays, RankedBars, TopicsTable } from "./Insights";

const summary: InsightsSummary = {
  range: { start: "2026-11-28", end: "2026-11-30" },
  totals: {
    conversations: 12,
    automated_resolution_rate: 0.5,
    resolution_rate: 0.75,
    escalation_rate: 0.3333,
    avg_turns: 4.25,
    p95_latency_ms: 11200,
    cost_per_conversation_usd: 0.1072,
    total_cost_usd: 1.278,
  },
  by_day: [
    { date: "2026-11-28", total: 5, by_channel: { web: 3, email: 1, sms: 1, cli: 0 } },
    { date: "2026-11-29", total: 0, by_channel: { web: 0, email: 0, sms: 0, cli: 0 } },
    { date: "2026-11-30", total: 7, by_channel: { web: 7, email: 0, sms: 0, cli: 0 } },
  ],
  escalation_reasons: [
    { reason: "human_request", count: 3 },
    { reason: "refund_limit", count: 1 },
  ],
  per_aop: [
    { aop: "return_item", conversations: 8, automated_resolution_rate: 0.5, resolution_rate: 0.875, escalation_rate: 0.25, avg_turns: 5, flags: 2 },
    { aop: "(no procedure)", conversations: 4, automated_resolution_rate: 0.5, resolution_rate: 0.5, escalation_rate: 0.5, avg_turns: 2.5, flags: 0 },
  ],
  flags: { total: 2, open: 1, confirmed: 1, false_positive: 0, by_rule: [{ rule_id: "refund_issued", severity: "low", count: 2, open: 1 }] },
};

describe("Insights", () => {
  it("shows the headline rates as tiles", () => {
    render(<KpiTiles summary={summary} />);
    const tiles = screen.getByTestId("kpis");
    expect(within(tiles).getByText("50.0%")).toBeTruthy(); // automated resolution
    expect(within(tiles).getByText("75.0%")).toBeTruthy();
    expect(within(tiles).getByText("33.3%")).toBeTruthy();
    expect(within(tiles).getByText("11.2s")).toBeTruthy();
    expect(within(tiles).getByText("$0.107")).toBeTruthy();
    expect(within(tiles).getByText("$1.28 total")).toBeTruthy();
  });

  it("stacks a bar per channel per day, in fixed channel colors, with a hover tooltip", () => {
    render(<DailyChart days={summary.by_day} />);
    const chart = screen.getByTestId("daily-chart");
    const fills = Array.from(chart.querySelectorAll("rect, path"))
      .map((el) => el.getAttribute("fill"))
      .filter((f) => f && f !== "transparent");
    // Day 1: web + email + sms; day 2: nothing; day 3: web only.
    expect(fills).toEqual([CHANNEL_COLORS.web, CHANNEL_COLORS.email, CHANNEL_COLORS.sms, CHANNEL_COLORS.web]);
    expect(screen.getByLabelText("Legend").textContent).toBe("WebEmailSMS");

    fireEvent.mouseEnter(screen.getByTestId("day-2026-11-28"));
    const tip = screen.getByRole("tooltip");
    expect(tip.textContent).toContain("2026-11-28: 5");
    expect(tip.textContent).toContain("email 1");
  });

  it("has a table view of the same numbers", () => {
    render(<DailyChart days={summary.by_day} />);
    fireEvent.click(screen.getByText("Show table"));
    const rows = within(screen.getByTestId("daily-table")).getAllByRole("row");
    expect(rows).toHaveLength(4); // header + 3 days
    expect(rows[1].textContent).toBe("2026-11-283115");
  });

  it("ranks reasons and lists procedures", () => {
    render(<RankedBars title="Top escalation reasons" items={summary.escalation_reasons} empty="none" />);
    expect(screen.getByText("human_request")).toBeTruthy();
    render(<AopTable rows={summary.per_aop} />);
    const rows = within(screen.getByTestId("aop-table")).getAllByRole("row");
    expect(rows[1].textContent).toContain("return_item");
    expect(rows[1].textContent).toContain("87.5%");
  });

  it("marks unrouted topics as new AOP candidates, and says how to cluster when there are none", () => {
    const topics: Topics = {
      range: summary.range,
      run_id: 3,
      run_created_at: "2026-11-30T10:00:00Z",
      clustered: 9,
      topics: [
        {
          cluster: 0,
          label: "Gift cards",
          description: "",
          named_by: "llm",
          keywords: ["gift", "card"],
          examples: ["do you sell gift cards?"],
          conversations: 4,
          resolution_rate: 0.25,
          escalation_rate: 0.75,
          automated_resolution_rate: 0,
          top_aops: [{ reason: "(no procedure)", count: 4 }],
          unrouted_share: 1,
          new_aop_candidate: true,
        },
      ],
    };
    render(<TopicsTable topics={topics} />);
    expect(screen.getByText("New AOP candidate")).toBeTruthy();
    expect(screen.getByText("“do you sell gift cards?”")).toBeTruthy();
    render(<TopicsTable topics={{ ...topics, run_id: null, topics: [] }} />);
    expect(screen.getByText(/No topics yet/)).toBeTruthy();
  });

  it("computes UTC date ranges and routes the new tabs", () => {
    expect(lastDays(7, new Date("2026-11-30T23:30:00Z"))).toEqual({ start: "2026-11-24", end: "2026-11-30" });
    expect(tabFromPath("/console/insights")).toBe("insights");
    expect(tabFromPath("/console/watchtower")).toBe("watchtower");
  });
});
