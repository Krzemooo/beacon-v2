import type { ReviewComment } from "../../api/client";

/** Who wrote a comment and how far along it is, as words (never colour alone). */
export function CommentLabels({ comment }: { comment: ReviewComment }) {
  return (
    <span className="cr-labels">
      {comment.author_kind === "reviewer_model" ? (
        <span className="chip cr-by-model">review model</span>
      ) : (
        <span className="chip">you</span>
      )}
      {comment.state === "submitted" && <span className="chip">submitted</span>}
      {comment.state === "draft" && comment.outdated && (
        <span className="chip chip-stale">outdated: on an older commit, not submitted</span>
      )}
      {comment.state === "draft" && !comment.outdated && (
        <span className="hint">draft · {lineOf(comment)}</span>
      )}
    </span>
  );
}

/** "line 12", or "old line 12" for a removed line. */
export function lineOf(comment: ReviewComment): string {
  return `${comment.side === "LEFT" ? "old line" : "line"} ${comment.line}`;
}

/** The line a comment is on: "src/app.py, line 12" (old numbering for a removed line). */
export function commentPlace(comment: ReviewComment): string {
  return `${comment.path}, ${lineOf(comment)}`;
}

/**
 * The code a model comment quotes: the review model's comment was kept only
 * because this is in the code it was shown. Model text: shown as text only.
 */
export function Evidence({ comment }: { comment: ReviewComment }) {
  if (!comment.evidence) return null;
  return (
    <p className="cr-quote">
      <span className="visually-hidden">Quoted code: </span>
      <code>{comment.evidence}</code>
    </p>
  );
}

/** A comment read-only. Its body is GitHub, model or operator text: shown as text only. */
export function CommentView({ comment }: { comment: ReviewComment }) {
  return (
    <div className={commentClass(comment)}>
      <CommentLabels comment={comment} />
      <p className="cr-body">{comment.body}</p>
      <Evidence comment={comment} />
    </div>
  );
}

/** The comment's frame: its edge says who wrote it, and the labels say it in words. */
export function commentClass(comment: ReviewComment): string {
  return comment.author_kind === "reviewer_model" ? "cr-comment cr-comment-model" : "cr-comment";
}
