import { useMutation } from "@tanstack/react-query";
import { Fragment, useState } from "react";
import { Link } from "react-router";
import { api, type CommentSide, type ReviewComment, type ReviewFile } from "../../api/client";
import {
  commentSide,
  commentsByLine,
  lineKey,
  parsePatch,
  useRefreshReview,
  type DiffLine,
} from "../../reviews";
import { sessionPath } from "../sessions/SessionBits";
import { CommentView } from "./CommentBits";
import { DraftItem } from "./DraftItem";

type Target = { side: CommentSide; no: number };
type Open = { mode: "comment" | "consult"; target: Target | null } | null;

const SIGN = { add: "+", del: "-", context: " ", hunk: "", note: "" } as const;

/** Keys of the comments that belong under a line: an unchanged line is on both sides. */
function keysOf(line: DiffLine): string[] {
  const keys: string[] = [];
  if (line.newNo !== null && line.kind !== "del") keys.push(lineKey("RIGHT", line.newNo));
  if (line.oldNo !== null && line.kind !== "add") keys.push(lineKey("LEFT", line.oldNo));
  return keys;
}

const describe = ({ side, no }: Target) => `${side === "LEFT" ? "old line" : "line"} ${no}`;

/**
 * One file's unified diff, line by line. A line GitHub accepts a comment on
 * has buttons to draft one or to ask the agent; drafts (editable) and
 * submitted comments sit under their line.
 */
export function DiffTable({
  taskId,
  file,
  comments,
}: {
  taskId: string;
  file: ReviewFile;
  comments: ReviewComment[];
}) {
  const [open, setOpen] = useState<Open>(null);
  const byLine = commentsByLine(comments, file.path);
  const lines = parsePatch(file.patch ?? "");
  const close = () => setOpen(null);

  return (
    <div className="cr-diff-wrap">
      <div className="cr-pane-tools">
        <p className="hint">Point at a changed line and press + to draft a comment on it.</p>
        <button
          type="button"
          className="btn-sm btn-ghost"
          onClick={() => setOpen({ mode: "consult", target: null })}
        >
          Ask the agent about this file
        </button>
      </div>
      {open?.mode === "consult" && open.target === null && (
        <ConsultBox taskId={taskId} path={file.path} target={null} onClose={close} />
      )}
      <table className="cr-diff">
        <caption className="visually-hidden">Changes in {file.path}</caption>
        <tbody>
          {lines.map((line, index) => {
            const target = commentSide(line, file);
            const here = keysOf(line).flatMap((key) => byLine.get(key) ?? []);
            const active =
              open?.target && target && open.target.side === target.side && open.target.no === target.no
                ? open
                : null;
            return (
              <Fragment key={index}>
                <tr className={`cr-line cr-${line.kind}${here.length > 0 ? " cr-hot" : ""}`}>
                  <td className="cr-no">{line.oldNo}</td>
                  <td className="cr-no">{line.newNo}</td>
                  <td className="cr-act">
                    {target && (
                      <>
                        <button
                          type="button"
                          className="btn-sm btn-ghost"
                          aria-label={`Comment on ${describe(target)}`}
                          onClick={() => setOpen({ mode: "comment", target })}
                        >
                          +
                        </button>
                        <button
                          type="button"
                          className="btn-sm btn-ghost"
                          aria-label={`Ask the agent about ${describe(target)}`}
                          onClick={() => setOpen({ mode: "consult", target })}
                        >
                          ?
                        </button>
                      </>
                    )}
                  </td>
                  <td className="cr-code">
                    <code>
                      <span aria-hidden="true">{SIGN[line.kind]}</span>
                      {line.text}
                    </code>
                  </td>
                </tr>
                {(here.length > 0 || active) && target && (
                  <tr className="cr-inline">
                    <td colSpan={4}>
                      {here.map((comment) =>
                        comment.state === "draft" ? (
                          <DraftItem key={comment.comment_id} taskId={taskId} draft={comment} />
                        ) : (
                          <CommentView key={comment.comment_id} comment={comment} />
                        ),
                      )}
                      {active?.mode === "comment" && (
                        <CommentBox taskId={taskId} path={file.path} target={target} onClose={close} />
                      )}
                      {active?.mode === "consult" && (
                        <ConsultBox taskId={taskId} path={file.path} target={target} onClose={close} />
                      )}
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function CommentBox({
  taskId,
  path,
  target,
  onClose,
}: {
  taskId: string;
  path: string;
  target: Target;
  onClose: () => void;
}) {
  const refresh = useRefreshReview(taskId);
  const [body, setBody] = useState("");
  const save = useMutation({
    mutationFn: () => api.addComment(taskId, { path, line: target.no, side: target.side, body }),
    onSuccess: async () => {
      await refresh();
      onClose();
    },
  });
  return (
    <form
      className="cr-box"
      aria-label={`Draft comment on ${describe(target)}`}
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate();
      }}
    >
      <label>
        Your comment
        <textarea
          value={body}
          onChange={(e) => setBody(e.target.value)}
          rows={3}
          maxLength={10000}
          required
        />
      </label>
      <div className="actions">
        <button type="submit" className="btn-primary btn-sm" disabled={save.isPending || !body.trim()}>
          Save draft
        </button>
        <button type="button" className="btn-sm" onClick={onClose}>
          Cancel
        </button>
      </div>
      {save.error && <p role="alert">{save.error.message}</p>}
    </form>
  );
}

/** Ask the session that last held the task about a file or line; shows where it went. */
function ConsultBox({
  taskId,
  path,
  target,
  onClose,
}: {
  taskId: string;
  path: string;
  target: Target | null;
  onClose: () => void;
}) {
  const refresh = useRefreshReview(taskId);
  const [question, setQuestion] = useState("");
  const send = useMutation({
    // The API takes one line number; for a removed line it is the old number.
    mutationFn: () => api.consult(taskId, { path, line: target?.no ?? null, question }),
    onSuccess: refresh,
  });
  const place = target ? describe(target) : "this file";
  return (
    <div className="cr-box" role="dialog" aria-label={`Ask the agent about ${place}`}>
      {send.data ? (
        <p role="status">
          Sent to session <Link to={sessionPath(send.data.session_id)}>{send.data.session_id}</Link>.
        </p>
      ) : (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            send.mutate();
          }}
        >
          <label>
            Question
            <textarea
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              rows={3}
              maxLength={4000}
              required
            />
          </label>
          <div className="actions">
            <button
              type="submit"
              className="btn-primary btn-sm"
              disabled={send.isPending || !question.trim()}
            >
              Send question
            </button>
          </div>
        </form>
      )}
      <div className="actions">
        <button type="button" className="btn-sm" onClick={onClose}>
          Close
        </button>
      </div>
      {send.error && <p role="alert">{send.error.message}</p>}
    </div>
  );
}
