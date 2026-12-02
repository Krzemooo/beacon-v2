import { render, screen } from "@testing-library/react";
import type { SessionStatus } from "../api/client";
import { StatusPill } from "./StatusPill";

const STATUSES: SessionStatus[] = ["working", "idle", "waiting", "error", "done"];

test.each(STATUSES)("the %s pill names its status in words, with a decorative icon", (status) => {
  render(<StatusPill status={status} />);
  const pill = screen.getByText(status);
  expect(pill).toHaveClass("pill", `pill-${status}`);
  // The icon is there for the eye only; a screen reader reads the word.
  expect(pill.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
});
