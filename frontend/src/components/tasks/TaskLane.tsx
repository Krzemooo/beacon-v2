import type { ReactNode } from "react";
import type { Column } from "../../tasks";

/**
 * One lane of the board: a header (name, what it means, how many) over a
 * body that scrolls on its own. `footer` sits at the end of the body.
 */
export function TaskLane({
  lane,
  title,
  subtitle,
  count,
  empty,
  children,
  footer,
}: {
  lane: Column;
  title: string;
  subtitle: string;
  count: number;
  empty: string;
  children: ReactNode;
  footer?: ReactNode;
}) {
  // "in progress" -> "in-progress": a class name and an id cannot hold a space.
  const slug = lane.replace(" ", "-");
  const headingId = `lane-${slug}`;
  return (
    <section className={`lane lane-${slug}`} aria-labelledby={headingId}>
      <header className="lane-header">
        <div>
          <h3 id={headingId} className="kicker">
            <span className="lane-mark" aria-hidden="true" />
            {title}
          </h3>
          <p className="meta">{subtitle}</p>
        </div>
        <span className="lane-count">
          {count}
          <span className="visually-hidden"> {count === 1 ? "task" : "tasks"}</span>
        </span>
      </header>
      <div className="lane-body">
        {count === 0 ? <p className="empty">{empty}</p> : children}
        {footer}
      </div>
    </section>
  );
}
