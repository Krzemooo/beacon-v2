import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, vi } from "vitest";
import {
  CLOSED_VISIBLE,
  closedLabel,
  closedSummary,
  columnOf,
  groupByLane,
  leaseFraction,
  shortId,
  useNow,
  waitingOn,
} from "./tasks";
import { lease, task } from "./test/fakes";
import type { TaskStatus } from "./api/client";

const ALL_STATUSES: TaskStatus[] = [
  "queued",
  "assigned",
  "in_progress",
  "blocked",
  "review",
  "done",
  "failed",
  "cancelled",
];

test.each([
  ["queued", "queued"],
  ["assigned", "in progress"],
  ["in_progress", "in progress"],
  ["blocked", "in progress"],
  ["review", "review"],
  ["done", "closed"],
  ["failed", "closed"],
  ["cancelled", "closed"],
] as const)("%s goes to the %s lane", (status, lane) => {
  expect(columnOf(status)).toBe(lane);
});

test("grouping keeps the server's order and loses no task", () => {
  const tasks = ALL_STATUSES.flatMap((status) => [
    task({ task_id: `${status}-1`, status }),
    task({ task_id: `${status}-2`, status }),
  ]);
  const lanes = groupByLane(tasks);
  expect(lanes.queued.map((t) => t.task_id)).toEqual(["queued-1", "queued-2"]);
  expect(Object.values(lanes).flat()).toHaveLength(tasks.length);
  expect(CLOSED_VISIBLE).toBeGreaterThan(0);
});

test("the closed summary counts each outcome and leaves out zeros", () => {
  const closed = [
    task({ status: "done" }),
    task({ status: "done" }),
    task({ status: "cancelled" }),
  ];
  expect(closedSummary(closed)).toBe("2 done · 1 cancelled");
  expect(closedSummary([])).toBe("");
});

test("a task waits only for a dependency that is not done", () => {
  const dep = task({ task_id: "dep", title: "The first step", status: "in_progress" });
  const byId = new Map([[dep.task_id, dep]]);
  expect(waitingOn(task({ depends_on: "dep" }), byId)).toEqual({ id: "dep", title: "The first step" });
  expect(waitingOn(task({ depends_on: "gone" }), byId)).toEqual({ id: "gone", title: null });
  expect(waitingOn(task({ depends_on: null }), byId)).toBeNull();
  expect(waitingOn(task({ depends_on: "dep", status: "review" }), byId)).toBeNull();
  const done = new Map([["dep", { ...dep, status: "done" as const }]]);
  expect(waitingOn(task({ depends_on: "dep" }), done)).toBeNull();
});

describe("leaseFraction", () => {
  const claimed = "2026-11-21T12:00:00Z";
  const now = Date.parse("2026-11-21T12:10:00Z");

  test("is what is left of the span from the last event to the expiry", () => {
    const l = lease({ claimed_at: claimed, lease_expires_at: "2026-11-21T12:30:00Z" });
    // last event 12:05, expiry 12:30: 25 min span, 20 left at 12:10.
    expect(leaseFraction(l, "2026-11-21T12:05:00Z", now)).toBeCloseTo(0.8);
  });

  test("starts at the claim when the session has not reported since", () => {
    const l = lease({ claimed_at: "2026-11-21T12:06:00Z", lease_expires_at: "2026-11-21T12:21:00Z" });
    expect(leaseFraction(l, "2026-11-21T11:00:00Z", now)).toBeCloseTo(11 / 15);
  });

  test("stays between 0 and 1", () => {
    const l = lease({ claimed_at: claimed, lease_expires_at: "2026-11-21T12:05:00Z" });
    expect(leaseFraction(l, claimed, now)).toBe(0);
    expect(leaseFraction(l, claimed, Date.parse("2026-11-21T11:00:00Z"))).toBe(1);
  });

  test("is unknown without an expiry or without the session", () => {
    expect(leaseFraction(lease({ lease_expires_at: null }), claimed, now)).toBeNull();
    expect(leaseFraction(lease(), undefined, now)).toBeNull();
  });
});

test("a long session id is shortened and a short one is kept", () => {
  expect(shortId("4f1c9d2a0b7a2")).toBe("4f1c…a2");
  expect(shortId("s1")).toBe("s1");
});

test("closed tasks say how long ago, with yesterday spelled out", () => {
  const now = Date.parse("2026-11-21T12:00:00Z");
  expect(closedLabel("2026-11-21T10:00:00Z", now)).toBe("Closed 2 h ago");
  expect(closedLabel("2026-11-20T10:00:00Z", now)).toBe("Closed yesterday");
  expect(closedLabel("2026-11-18T12:00:00Z", now)).toBe("Closed 3 d ago");
});

describe("useNow", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  test("ticks while mounted and stops when unmounted", () => {
    const { result, unmount } = renderHook(() => useNow(1000));
    const first = result.current;
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(result.current - first).toBe(3000);

    unmount();
    expect(vi.getTimerCount()).toBe(0);
  });
});
