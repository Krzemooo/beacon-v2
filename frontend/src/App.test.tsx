import { render, screen } from "@testing-library/react";
import { afterEach, vi } from "vitest";
import { App } from "./App";

function mockFetch(status: number, body: unknown) {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status })),
  );
}

afterEach(() => vi.unstubAllGlobals());

test("shows a healthy backend", async () => {
  mockFetch(200, { status: "ok", database: "ok", version: "0.1.0" });
  render(<App />);
  const line = await screen.findByText(/v0\.1\.0/);
  expect(line).toHaveTextContent("Backend ok, database ok · v0.1.0");
});

test("shows a degraded backend from a 503", async () => {
  mockFetch(503, { status: "degraded", database: "unreachable", version: "0.1.0" });
  render(<App />);
  expect(await screen.findByText("unreachable")).toBeInTheDocument();
});

test("shows an error when the backend is down", async () => {
  mockFetch(502, "Bad Gateway");
  render(<App />);
  expect(await screen.findByRole("alert")).toHaveTextContent("HTTP 502");
});
