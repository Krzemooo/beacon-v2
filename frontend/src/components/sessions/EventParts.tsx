import type { ComponentType, ReactNode } from "react";
import type { Block, EventDescription, Inline } from "../../eventText";
import {
  BellIcon,
  CheckIcon,
  ChatIcon,
  DotIcon,
  FileIcon,
  GlobeIcon,
  PauseIcon,
  PencilIcon,
  PlugIcon,
  PulseIcon,
  SearchIcon,
  SparkleIcon,
  TerminalIcon,
  WrenchIcon,
  XIcon,
} from "../icons";

function iconFor(d: EventDescription): ComponentType {
  switch (d.kind) {
    case "command":
      return TerminalIcon;
    case "file":
      // Reading is a file; writing in any form is the pencil.
      return d.tool === "Read" || d.tool === "LS" ? FileIcon : PencilIcon;
    case "search":
      return SearchIcon;
    case "web":
      return GlobeIcon;
    case "agent":
    case "skill":
      return SparkleIcon;
    case "mcp":
      return PlugIcon;
    case "tool":
      return WrenchIcon;
    case "prompt":
      return ChatIcon;
    case "finished":
      return CheckIcon;
    case "notice":
      return BellIcon;
    case "failed":
      return XIcon;
    case "start":
      return PulseIcon;
    case "end":
      return PauseIcon;
    default:
      return DotIcon;
  }
}

/** What an event is, as a small label: an icon for its kind and the tool's name (or "Finished", "Notice"...). */
export function KindChip({ description, title }: { description: EventDescription; title?: string }) {
  const Icon = iconFor(description);
  return (
    <span className="chip chip-tool-call" title={title}>
      <Icon />
      {description.label}
    </span>
  );
}

/**
 * The mark of a message that was cut: a muted "…" (tooltip and a hidden
 * "(cut)" say why), placed at the end of the text it follows. The text itself
 * has no "…" of its own (`describeEvent` takes it off), so it shows once.
 */
export function CutMark() {
  return (
    <span className="cut" title="The reporter cut this message here">
      <span aria-hidden="true">{"\u2026"}</span>
      <span className="visually-hidden"> (cut)</span>
    </span>
  );
}

/** A file path: the directory muted, the file name strong. */
export function PathText({ path }: { path: { dir: string; name: string } }) {
  return (
    <span className="path mono">
      {path.dir && <span className="path-dir">{path.dir}</span>}
      <strong className="path-name">{path.name}</strong>
    </span>
  );
}

// --- markdown tokens as React elements ----------------------------------------------------
// The parser (eventText.ts) returns tokens, never markup; each one becomes a
// text node or an element created here, so nothing in a message is HTML.

function Inlines({ inlines }: { inlines: Inline[] }) {
  return (
    <>
      {inlines.map((inline, i) => {
        if (inline.kind === "bold") return (
            <strong key={i}>
              <Inlines inlines={inline.children} />
            </strong>
          );
        if (inline.kind === "code") return <code key={i}>{inline.text}</code>;
        return inline.text;
      })}
    </>
  );
}

// `tail` is what ends the text (the cut mark): inside the last paragraph or
// list item, so it follows the words on the same line.
function BlockView({ block, tail }: { block: Block; tail?: ReactNode }) {
  switch (block.kind) {
    case "paragraph":
      return (
        <p>
          <Inlines inlines={block.inlines} />
          {tail}
        </p>
      );
    case "list": {
      const items = block.items.map((item, i) => (
        <li key={i}>
          <Inlines inlines={item} />
          {i === block.items.length - 1 && tail}
        </li>
      ));
      return block.ordered ? <ol>{items}</ol> : <ul>{items}</ul>;
    }
    case "table":
      return (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                {block.header.map((cell, i) => (
                  <th key={i} scope="col">
                    <Inlines inlines={cell} />
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((row, r) => (
                <tr key={r}>
                  {row.map((cell, c) => (
                    <td key={c}>
                      <Inlines inlines={cell} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    case "pre":
      return (
        <pre>
          {block.text}
          {tail}
        </pre>
      );
  }
}

/** The blocks `parseMarkdown` found: paragraphs, bold, code, lists and small real tables. */
export function Markdown({ blocks, tail }: { blocks: Block[]; tail?: ReactNode }) {
  const last = blocks.length - 1;
  // A table has no line to end on, so the tail follows it as a line of its own.
  const tailAfter = blocks[last]?.kind === "table" ? tail : null;
  return (
    <div className="md">
      {blocks.map((block, i) => (
        <BlockView key={i} block={block} tail={i === last && block.kind !== "table" ? tail : undefined} />
      ))}
      {tailAfter && <p>{tailAfter}</p>}
    </div>
  );
}
