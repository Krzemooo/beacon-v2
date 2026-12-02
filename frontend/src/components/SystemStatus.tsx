import type { ComponentType, ReactNode } from "react";
import { useAiStatus } from "../chat";
import type { Connection } from "../PanelLayout";
import { useHealth, useMachines } from "../queries";
import {
  DEFAULT_STALE_AFTER_S,
  aiLine,
  databaseLine,
  machinesLine,
  workerLine,
  type StatusLine,
  type Tone,
} from "../systemStatus";
import {
  DatabaseIcon,
  DotIcon,
  MonitorIcon,
  RingIcon,
  ServerIcon,
  SignalIcon,
  SparkleIcon,
  XIcon,
} from "./icons";

const CONNECTION: Record<Connection, StatusLine> = {
  live: { tone: "ok", text: "live" },
  connecting: { tone: "unknown", text: "connecting" },
  reconnecting: { tone: "warn", text: "reconnecting" },
};

// The shape changes with the tone as well as the colour: a filled dot when
// all is well, a ring when partly or not known, an x when broken.
const TONE_ICON: Record<Tone, ComponentType> = {
  ok: DotIcon,
  warn: RingIcon,
  bad: XIcon,
  unknown: RingIcon,
};

/**
 * The bottom of the sidebar: is the panel live, is the backend healthy, how
 * many machines report, can the orchestrator reach its model. Every line has
 * a state for "still asking" and "could not ask"; none of them throws.
 */
export function SystemStatus({ connection }: { connection: Connection }) {
  const health = useHealth();
  const machines = useMachines();
  const ai = useAiStatus();
  const now = Date.now();

  const staleAfter = health.data?.stale_after_seconds ?? DEFAULT_STALE_AFTER_S;
  const fleet = machinesLine(machines, staleAfter, now);
  const share = fleet.total > 0 ? Math.round((fleet.reporting / fleet.total) * 100) : 0;

  return (
    <section className="sys-status" aria-labelledby="sys-status-title">
      <h2 id="sys-status-title" className="kicker">
        System status
      </h2>
      <ul>
        <Row icon={SignalIcon} label="Live updates" line={CONNECTION[connection]} />
        <Row icon={DatabaseIcon} label="Database" line={databaseLine(health)} />
        <Row icon={ServerIcon} label="Worker" line={workerLine(health, now)} />
        <Row icon={MonitorIcon} label="Machines" line={fleet}>
          {/* Machines reporting, as a bar; the numbers beside it say the same. */}
          <span className="meter" aria-hidden="true">
            <span style={{ width: `${share}%` }} />
          </span>
        </Row>
        <Row icon={SparkleIcon} label="AI endpoint" line={aiLine(ai)} />
      </ul>
      <p className="sys-version">
        {health.data ? `Beacon ${health.data.version}` : "Beacon, version unknown"}
      </p>
    </section>
  );
}

function Row({
  icon: Icon,
  label,
  line,
  children,
}: {
  icon: ComponentType;
  label: string;
  line: StatusLine;
  children?: ReactNode;
}) {
  const ToneIcon = TONE_ICON[line.tone];
  return (
    <li className="sys-row">
      <span className="sys-label">
        <Icon />
        {label}
      </span>
      <span className={`sys-value tone-${line.tone}`}>
        <ToneIcon />
        {line.text}
      </span>
      {children}
    </li>
  );
}
