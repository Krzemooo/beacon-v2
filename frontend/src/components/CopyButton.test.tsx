import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, vi } from "vitest";
import { CopyButton, IdLine } from "./CopyButton";

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const ID = "01a25288-09e2-7551-a1c0-da5be035e8f2";

test("copies the whole ID and says so, keeping the button's name", async () => {
  const user = userEvent.setup();
  render(<IdLine label="Session ID" value={ID} />);

  await user.click(screen.getByRole("button", { name: "Copy session ID" }));

  expect(await navigator.clipboard.readText()).toBe(ID);
  expect(screen.getByRole("status")).toHaveTextContent("Copied");
  expect(screen.getByRole("button", { name: "Copy session ID" })).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("the Copied note goes away on its own", async () => {
  userEvent.setup(); // only for its clipboard stand-in: the click below needs no pauses
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  render(<CopyButton value={ID} what="session ID" />);
  fireEvent.click(screen.getByRole("button", { name: "Copy session ID" }));
  await act(async () => {}); // let the clipboard's promise settle
  expect(screen.getByRole("status")).toHaveTextContent("Copied");

  act(() => vi.advanceTimersByTime(1_999));
  expect(screen.getByRole("status")).toHaveTextContent("Copied");
  act(() => vi.advanceTimersByTime(1));
  expect(screen.getByRole("status")).toHaveTextContent("");
});

test("a refused clipboard shows the value to copy by hand", async () => {
  const user = userEvent.setup();
  vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new DOMException("denied", "NotAllowedError"));
  render(<CopyButton value={ID} text="Copy ID" what="of #3" />);

  await user.click(screen.getByRole("button", { name: "Copy ID of #3" }));

  expect(await screen.findByRole("alert")).toHaveTextContent(`Copy it by hand: ${ID}`);
  expect(screen.getByRole("status")).toHaveTextContent("");
});

test("a page without the Clipboard API (plain http) falls back the same way", async () => {
  const user = userEvent.setup();
  // What a browser gives a page outside a secure context.
  vi.spyOn(navigator, "clipboard", "get").mockReturnValue(undefined as unknown as Clipboard);
  render(<CopyButton value={ID} what="session ID" />);

  await user.click(screen.getByRole("button", { name: "Copy session ID" }));

  expect(await screen.findByRole("alert")).toHaveTextContent(ID);
});
