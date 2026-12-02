import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import { App } from "./App";
import { FakeEventSource, json, routeFetch, session } from "./test/fakes";

beforeEach(() => {
  window.history.replaceState({}, "", "/"); // the browser router reads the real URL
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

test("explains a deployment without login configured", async () => {
  routeFetch({ "GET /api/auth/me": () => json(200, { configured: false, authenticated: false }) });
  render(<App />);
  expect(await screen.findByRole("alert")).toHaveTextContent("BEACON_PANEL_PASSWORD_HASH");
});

test("a wrong password says so", async () => {
  routeFetch({
    "GET /api/auth/me": () => json(200, { configured: true, authenticated: false }),
    "POST /api/auth/login": () => json(401, { detail: "wrong password" }),
  });
  render(<App />);
  await userEvent.type(await screen.findByLabelText("Password"), "nope");
  await userEvent.click(screen.getByRole("button", { name: "Log in" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Wrong password.");
});

test("logging in opens the board", async () => {
  let loggedIn = false;
  routeFetch({
    "GET /api/auth/me": () => json(200, { configured: true, authenticated: loggedIn }),
    "POST /api/auth/login": () => {
      loggedIn = true;
      return json(204, null);
    },
    "GET /api/sessions": () => json(200, [session({ machine: "studio" })]),
  });
  render(<App />);
  await userEvent.type(await screen.findByLabelText("Password"), "right");
  await userEvent.click(screen.getByRole("button", { name: "Log in" }));
  // The panel is up: its top bar shows the stream connecting.
  await within(await screen.findByRole("banner")).findByText("Connecting");
  act(() => FakeEventSource.latest().emit("hello", {}));
  expect(await screen.findByText("studio")).toBeInTheDocument();
});

test("shows an unreachable backend", async () => {
  routeFetch({ "GET /api/auth/me": () => json(502, "Bad Gateway") });
  render(<App />);
  expect(await screen.findByRole("alert")).toHaveTextContent("HTTP 502");
});

test("the machines page keeps the board's stream open", async () => {
  routeFetch({
    "GET /api/auth/me": () => json(200, { configured: true, authenticated: true }),
    "GET /api/sessions": () => json(200, []),
    "GET /api/machines": () => json(200, []),
  });
  render(<App />);
  await userEvent.click(await screen.findByRole("link", { name: "Machines" }));
  expect(await screen.findByRole("button", { name: "Add machine" })).toBeInTheDocument();
  expect(window.location.pathname).toBe("/machines");
  expect(FakeEventSource.instances).toHaveLength(1);
  expect(FakeEventSource.latest().closed).toBe(false);
});

test("a deep link opens that page", async () => {
  window.history.replaceState({}, "", "/machines");
  routeFetch({
    "GET /api/auth/me": () => json(200, { configured: true, authenticated: true }),
    "GET /api/sessions": () => json(200, []),
    "GET /api/machines": () => json(200, []),
  });
  render(<App />);
  expect(await screen.findByRole("button", { name: "Add machine" })).toBeInTheDocument();
});

test("a 401 from a query shows the login screen", async () => {
  routeFetch({
    "GET /api/auth/me": () => json(200, { configured: true, authenticated: true }),
    "GET /api/sessions": () => json(401, { detail: "not logged in" }),
  });
  render(<App />);
  expect(await screen.findByLabelText("Password")).toBeInTheDocument();
});
