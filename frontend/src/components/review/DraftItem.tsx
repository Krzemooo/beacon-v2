import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { api, type ReviewComment } from "../../api/client";
import { useRefreshReview } from "../../reviews";
import { CommentLabels, Evidence, commentClass, commentPlace } from "./CommentBits";

/** One draft, under its line or in a list: read, edit or discard it. */
export function DraftItem({ taskId, draft }: { taskId: string; draft: ReviewComment }) {
  const refresh = useRefreshReview(taskId);
  const [editing, setEditing] = useState(false);
  const [body, setBody] = useState(draft.body);
  const save = useMutation({
    mutationFn: () => api.editComment(taskId, draft.comment_id, body),
    onSuccess: async () => {
      await refresh();
      setEditing(false);
    },
  });
  const discard = useMutation({
    mutationFn: () => api.discardComment(taskId, draft.comment_id),
    onSuccess: refresh,
  });
  const place = commentPlace(draft);
  return (
    <div className={commentClass(draft)}>
      <CommentLabels comment={draft} />
      {editing ? (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            save.mutate();
          }}
        >
          <label>
            Edit comment on {place}
            <textarea
              value={body}
              onChange={(e) => setBody(e.target.value)}
              rows={3}
              maxLength={10000}
              required
            />
          </label>
          <div className="actions">
            <button type="submit" className="btn-sm" disabled={save.isPending || !body.trim()}>
              Save
            </button>
            <button
              type="button"
              className="btn-sm"
              onClick={() => {
                setBody(draft.body);
                setEditing(false);
              }}
            >
              Cancel
            </button>
          </div>
        </form>
      ) : (
        <>
          <p className="cr-body">{draft.body}</p>
          <Evidence comment={draft} />
          <div className="actions">
            <button
              type="button"
              className="btn-sm"
              aria-label={`Edit draft on ${place}`}
              onClick={() => {
                setBody(draft.body);
                setEditing(true);
              }}
            >
              Edit
            </button>
            <button
              type="button"
              className="btn-sm btn-danger"
              aria-label={`Discard draft on ${place}`}
              disabled={discard.isPending}
              onClick={() => discard.mutate()}
            >
              Discard
            </button>
          </div>
        </>
      )}
      {(save.error ?? discard.error) && <p role="alert">{(save.error ?? discard.error)?.message}</p>}
    </div>
  );
}
