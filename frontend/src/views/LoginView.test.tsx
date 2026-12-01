import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, vi } from "vitest";
import { json, routeFetch } from "../test/fakes";
import { LoginView } from "./LoginView";

afterEach(() => vi.unstubAllGlobals());

test("Log in stays disabled until a password is typed", async () => {
  render(<LoginView onLoggedIn={() => undefined} />);
  expect(screen.getByRole("heading", { name: "Beacon" })).toBeInTheDocument();
  const button = screen.getByRole("button", { name: "Log in" });
  expect(button).toBeDisabled();
  await userEvent.type(screen.getByLabelText("Password"), "secret");
  expect(button).toBeEnabled();
});

test("a good password calls onLoggedIn", async () => {
  routeFetch({ "POST /api/auth/login": () => json(204, null) });
  const onLoggedIn = vi.fn();
  render(<LoginView onLoggedIn={onLoggedIn} />);
  await userEvent.type(screen.getByLabelText("Password"), "right");
  await userEvent.click(screen.getByRole("button", { name: "Log in" }));
  await vi.waitFor(() => expect(onLoggedIn).toHaveBeenCalled());
});

test("too many failed attempts say to try later, and the form stays usable", async () => {
  routeFetch({ "POST /api/auth/login": () => json(429, { detail: "slow down" }) });
  render(<LoginView onLoggedIn={() => undefined} />);
  await userEvent.type(screen.getByLabelText("Password"), "nope");
  await userEvent.click(screen.getByRole("button", { name: "Log in" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Too many failed attempts");
  expect(screen.getByRole("button", { name: "Log in" })).toBeEnabled();
});
