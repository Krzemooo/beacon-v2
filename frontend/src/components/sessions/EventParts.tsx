import type { ComponentType } from "react";
import type { EventDescription } from "../../eventText";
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
