import type { ReviewComment } from "../../api/client";

/** Who wrote a comment and how far along it is, as words (never colour alone). */
export function CommentLabels({ comment }: { comment: ReviewComment }) {
  return (
    <span className="cr-labels">
      {comment.author_kind === "reviewer_model" && (
        <span className="chip">suggested by the review model</span>
      )}
      {comment.state === "submitted" && <span className="chip">submitted</span>}
      {comment.state === "draft" && comment.outdated && (
        <span className="chip chip-stale">outdated: on an older commit, not submitted</span>
      )}
      {comment.state === "draft" && !comment.outdated && <span className="chip">draft</span>}
    </span>
  );
}

/** The line a comment is on: "src/app.py, line 12" (old numbering for a removed line). */
export function commentPlace(comment: ReviewComment): string {
  return `${comment.path}, ${comment.side === "LEFT" ? "old line" : "line"} ${comment.line}`;
}

/** A comment read-only. Its body is GitHub, model or operator text: shown as text only. */
export function CommentView({ comment }: { comment: ReviewComment }) {
  return (
    <div className="cr-comment">
      <CommentLabels comment={comment} />
      <p className="cr-body">{comment.body}</p>
    </div>
  );
}
