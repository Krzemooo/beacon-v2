import { safeHttpUrl } from "../../reviews";

/** "PR #12" opening GitHub in a new tab, with the PR's state as a word. */
export function PullRequestLink({
  number,
  url,
  state,
}: {
  number: number;
  url: string | null;
  state: string | null;
}) {
  const href = safeHttpUrl(url);
  const label = `PR #${number}`;
  return (
    <>
      {href ? (
        <a href={href} target="_blank" rel="noopener noreferrer">
          {label}
        </a>
      ) : (
        label
      )}
      {state && <span className="chip pr-state"> {state}</span>}
    </>
  );
}
