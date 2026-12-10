import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { api, type TaskDetail, type TaskSpec } from "../api/client";
import { useProjects } from "../queries";
import { toolProblem, useRefreshTasks } from "../tasks";

/**
 * Create a task, or edit one (`task` given). Editing a held task changes
 * its next attempt only: the session already has its brief.
 */
export function TaskForm({
  task,
  onDone,
  onCancel,
}: {
  task?: TaskDetail;
  onDone: (task: TaskDetail) => void;
  onCancel?: () => void;
}) {
  const refresh = useRefreshTasks();
  const projects = (useProjects().data ?? []).filter((p) => p.archived_at === null);
  const [title, setTitle] = useState(task?.title ?? "");
  const [brief, setBrief] = useState(task?.brief ?? "");
  const [acceptance, setAcceptance] = useState(task?.acceptance ?? "");
  const [projectId, setProjectId] = useState(task?.project_id ?? "");
  const [machine, setMachine] = useState(task?.machine ?? "");
  const [priority, setPriority] = useState(String(task?.priority ?? 0));
  const [maxAttempts, setMaxAttempts] = useState(String(task?.max_attempts ?? 3));
  const [repo, setRepo] = useState(task?.repo ?? "");
  const [baseBranch, setBaseBranch] = useState(task?.base_branch ?? "main");
  const [tools, setTools] = useState<string[]>(task?.permitted_tools ?? []);

  // The branch fields belong to a project that has repositories, and (as on
  // the server) can be set only while the task is queued.
  const repos = projects.find((p) => p.project_id === projectId)?.repos ?? [];
  const branchFields = repos.length > 0 && (task === undefined || task.status === "queued");
  const chosenRepo = repos.includes(repo) ? repo : repos[0];

  const save = useMutation({
    mutationFn: () => {
      // Empty optional fields are sent as null: "no constraint".
      const body: TaskSpec = {
        title,
        brief,
        acceptance: acceptance.trim() ? acceptance : null,
        project_id: projectId || null,
        machine: machine.trim() || null,
        priority: Number(priority),
        max_attempts: Number(maxAttempts),
        permitted_tools: tools.length > 0 ? tools : null,
      };
      if (branchFields) {
        // A single repository is picked by the server; several need a choice.
        body.repo = repos.length > 1 ? chosenRepo : null;
        body.base_branch = baseBranch.trim() || null;
      }
      return task ? api.updateTask(task.task_id, body) : api.createTask(body);
    },
    onSuccess: async (saved) => {
      await refresh();
      onDone(saved);
    },
  });

  return (
    <form
      className="panel task-form"
      aria-label={task ? "Edit task" : "New task"}
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate();
      }}
    >
      <h2 className="task-form-title">{task ? "Edit task" : "New task"}</h2>
      <label>
        Title
        <input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={200} required />
      </label>
      <label>
        Brief
        <textarea
          value={brief}
          onChange={(e) => setBrief(e.target.value)}
          maxLength={6000}
          rows={6}
          required
        />
      </label>
      <label>
        Acceptance criteria
        <textarea
          value={acceptance}
          onChange={(e) => setAcceptance(e.target.value)}
          maxLength={2000}
          rows={2}
        />
      </label>
      <div className="row-form">
        <label>
          Project
          <select value={projectId} onChange={(e) => setProjectId(e.target.value)}>
            <option value="">any project</option>
            {projects.map((p) => (
              <option key={p.project_id} value={p.project_id}>
                {p.slug}
              </option>
            ))}
          </select>
        </label>
        <label>
          Machine
          <input
            value={machine}
            onChange={(e) => setMachine(e.target.value)}
            placeholder="any machine"
          />
        </label>
        <label>
          Priority
          <input
            type="number"
            value={priority}
            onChange={(e) => setPriority(e.target.value)}
            min={-1000}
            max={1000}
          />
        </label>
        <label>
          Max attempts
          <input
            type="number"
            value={maxAttempts}
            onChange={(e) => setMaxAttempts(e.target.value)}
            min={1}
            max={20}
          />
        </label>
      </div>
      {branchFields && (
        <div className="row-form">
          {repos.length > 1 && (
            <label>
              Repository
              <select value={chosenRepo} onChange={(e) => setRepo(e.target.value)}>
                {repos.map((r) => (
                  <option key={r} value={r}>
                    {r}
                  </option>
                ))}
              </select>
            </label>
          )}
          <label>
            Base branch
            <input
              value={baseBranch}
              onChange={(e) => setBaseBranch(e.target.value)}
              maxLength={200}
              placeholder="main"
            />
          </label>
        </div>
      )}
      <ToolChips tools={tools} onChange={setTools} />
      <div className="actions">
        <button type="submit" className="btn-primary" disabled={save.isPending}>
          {task ? "Save" : "Create task"}
        </button>
        {onCancel && (
          <button type="button" onClick={onCancel}>
            Cancel
          </button>
        )}
      </div>
      {save.error && (
        <p className="field-error" role="alert">
          {save.error.message}
        </p>
      )}
    </form>
  );
}

/** The allowlist as chips. `*` and patterns are refused here as well as on the server. */
function ToolChips({ tools, onChange }: { tools: string[]; onChange: (tools: string[]) => void }) {
  const [draft, setDraft] = useState("");
  const [problem, setProblem] = useState<string | null>(null);

  function add() {
    const name = draft.trim();
    if (!name) return;
    const why = toolProblem(name);
    setProblem(why);
    if (why) return;
    if (!tools.includes(name)) onChange([...tools, name].sort());
    setDraft("");
  }

  return (
    <fieldset className="tools">
      <legend>Permitted tools</legend>
      <p className="hint">
        Exact tool names the session may be allowed to use without asking while it holds this
        task (Bash, Edit, mcp__server__tool). Grants also need BEACON_PERMISSIONS_ENABLED on the
        server and BEACON_PERMISSIONS=1 on the machine.
      </p>
      <div className="actions">
        {tools.map((tool) => (
          <span key={tool} className="chip chip-tool">
            {tool}{" "}
            <button
              type="button"
              className="chip-remove"
              aria-label={`Remove ${tool}`}
              onClick={() => onChange(tools.filter((t) => t !== tool))}
            >
              ×
            </button>
          </span>
        ))}
        <input
          aria-label="Tool name"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              add();
            }
          }}
          placeholder="Bash"
        />
        <button type="button" className="btn-sm" onClick={add}>
          Add tool
        </button>
      </div>
      {problem && (
        <p className="field-error" role="alert">
          {problem}
        </p>
      )}
    </fieldset>
  );
}
