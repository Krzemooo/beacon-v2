import { render, screen, within } from "@testing-library/react";
import { describe, expect, test } from "vitest";
import type { ChatMessage } from "../../api/chat";
import { ChatMarkdown, StoredMessage } from "./Message";

function answer(content: string): ChatMessage {
  return {
    message_id: "m1",
    seq: 1,
    role: "assistant",
    content,
    tool_calls: null,
    tool_call_id: null,
    tool_name: null,
    untrusted: false,
    model: "local-model",
    state: "complete",
    created_at: "2026-12-03T10:00:00Z",
  } as ChatMessage;
}

describe("the orchestrator's answer", () => {
  test("is formatted: a heading, a list, a table and code are real elements", () => {
    const text = [
      "### Sessions",
      "",
      "- **two** are live",
      "- one is `idle`",
      "",
      "| name | status |",
      "| --- | --- |",
      "| api | working |",
      "",
      "```",
      "docker compose ps",
      "```",
    ].join("\n");
    render(<StoredMessage message={answer(text)} />);
    expect(screen.getByRole("heading", { name: "Sessions" })).toBeInTheDocument();
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
    const table = screen.getByRole("table");
    expect(within(table).getByRole("cell", { name: "working" })).toBeInTheDocument();
    expect(screen.getByText("docker compose ps")).toBeInTheDocument();
    expect(screen.getByText("two").tagName).toBe("STRONG");
  });

  test("a heading with bold in it, as models write them, shows no asterisks", () => {
    const { container } = render(
      <StoredMessage message={answer("### \u2705 **Work rules**\n\n- **Never** act alone")} />,
    );
    const heading = screen.getByRole("heading", { name: "\u2705 Work rules" });
    expect(within(heading).getByText("Work rules").tagName).toBe("STRONG");
    expect(container).not.toHaveTextContent("**");
  });

  test("never becomes markup or a link, whatever the model echoes", () => {
    const text = "<img src=x onerror=alert(1)> [click](javascript:alert(1)) <script>boom()</script>";
    const { container } = render(<StoredMessage message={answer(text)} />);
    expect(container.querySelector("img, script, a")).toBeNull();
    expect(container).toHaveTextContent("<img src=x onerror=alert(1)>");
    expect(container).toHaveTextContent("<script>boom()</script>");
  });

  test("a streamed, unfinished answer keeps its cursor at the end of the last block", () => {
    const { container } = render(
      <ChatMarkdown text={"Two sessions\n\n```\nunfinished"} tail={<span data-testid="cursor" />} />,
    );
    const cursor = screen.getByTestId("cursor");
    expect(container.querySelector("pre")).toContainElement(cursor);
  });
});
