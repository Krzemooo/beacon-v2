import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { api, type UnassignedRepo } from "../api/client";
import { FolderIcon, PlusIcon } from "../components/icons";
import { useProjects, useRefreshProjects, useUnassignedRepos } from "../queries";
import { ago } from "../sessions";

export function ProjectsView() {
  const query = useProjects();
  const projects = query.data ?? [];
  const live = projects.filter((p) => !p.archived_at);
  const archived = projects.filter((p) => p.archived_at);

  return (
    <section className="page">
      {query.error && <p role="alert">{query.error.message}</p>}
      <NewProjectForm />
      <div className="card">
        <div className="card-header">
          <h2 className="card-title">Projects</h2>
          {projects.length > 0 && <span className="kicker">{projects.length} in total</span>}
        </div>
        {query.isPending ? (
          <p className="empty">Loading…</p>
        ) : query.error ? null : projects.length === 0 ? (
          <p className="empty">No projects yet. Create one above, then add its repositories.</p>
        ) : (
          <div className="table-wrap">
            <table className="stack">
              <thead>
                <tr>
                  <th>Project</th>
                  <th>Knowledge base</th>
                  <th>Repos</th>
                  <th>Sessions</th>
                </tr>
              </thead>
              <tbody>
                {[...live, ...archived].map((p) => (
                  <tr key={p.project_id} className={p.archived_at ? "stale" : undefined}>
                    <td className="head">
                      <div className="cell-title">
                        <Link to={`/projects/${p.slug}`}>{p.slug}</Link>{" "}
                        {p.archived_at && <span className="chip chip-stale">archived</span>}
                      </div>
                      <div className="meta">{p.name}</div>
                    </td>
                    <td className="inline">
                      {p.kb_path ? (
                        <span className="chip chip-tool">KB: {p.kb_path}</span>
                      ) : (
                        <span className="meta">none</span>
                      )}
                    </td>
                    <td className="inline" data-label="Repos">{p.repos.length}</td>
                    <td className="inline" data-label="Sessions">{p.session_count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
      <UnassignedRepos />
    </section>
  );
}

function NewProjectForm() {
  const refresh = useRefreshProjects();
  const [slug, setSlug] = useState("");
  const [name, setName] = useState("");
  const [kbPath, setKbPath] = useState("");
  const create = useMutation({
    mutationFn: api.createProject,
    onSuccess: () => {
      setSlug("");
      setName("");
      setKbPath("");
      return refresh();
    },
  });

  return (
    <form
      className="card form-last"
      onSubmit={(event) => {
        event.preventDefault();
        // An empty kb_path means "none": leave it out of the request.
        create.mutate({ slug, name, ...(kbPath ? { kb_path: kbPath } : {}) });
      }}
    >
      <div className="card-header">
        <h2 className="card-title">New project</h2>
      </div>
      <div className="form-grid">
        <label>
          Slug
          <input value={slug} onChange={(e) => setSlug(e.target.value)} required />
        </label>
        <label>
          Name
          <input value={name} onChange={(e) => setName(e.target.value)} required />
        </label>
        <label>
          KB path (optional)
          <input value={kbPath} onChange={(e) => setKbPath(e.target.value)} />
        </label>
      </div>
      {/* 400 (bad slug) and 409 (taken) belong next to the form, not in a page-level alert. */}
      {create.error && (
        <p className="field-error" role="alert">
          {create.error.message}
        </p>
      )}
      <div className="card-footer">
        <button type="submit" className="btn-primary" disabled={create.isPending}>
          <PlusIcon />
          New project
        </button>
      </div>
    </form>
  );
}

function UnassignedRepos() {
  const query = useUnassignedRepos();
  const repos = query.data ?? [];
  return (
    <div className="card">
      <div className="card-header">
        <h2 className="card-title">Unassigned repos</h2>
        {repos.length > 0 && <span className="kicker">{repos.length} waiting</span>}
      </div>
      <p className="hint">Repositories that sessions reported but no project owns yet.</p>
      {query.isPending ? (
        <p className="empty">Loading…</p>
      ) : query.error ? (
        <p role="alert">{query.error.message}</p>
      ) : repos.length === 0 ? (
        <p className="empty">Every repository seen so far belongs to a project.</p>
      ) : (
        <div className="table-wrap">
          <table className="stack">
            <thead>
              <tr>
                <th>Remote</th>
                <th>Sessions</th>
                <th>Last seen</th>
                <th>Example cwd</th>
                <th>
                  <span className="visually-hidden">Add to project</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {repos.map((repo) => (
                <UnassignedRow key={repo.git_remote} repo={repo} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function UnassignedRow({ repo }: { repo: UnassignedRepo }) {
  const refresh = useRefreshProjects();
  // Only live projects can take a repository.
  const live = (useProjects().data ?? []).filter((p) => !p.archived_at);
  const [target, setTarget] = useState("");
  const assign = useMutation({
    mutationFn: () => api.addRepo(target, repo.git_remote),
    onSuccess: refresh,
  });

  return (
    <tr>
      <td className="mono head">
        <span className="chip chip-project">
          <FolderIcon />
          {repo.git_remote}
        </span>
      </td>
      <td className="inline" data-label="Sessions">{repo.session_count}</td>
      <td className="inline" data-label="Last seen">
        <time dateTime={repo.last_seen_at}>{ago(repo.last_seen_at)} ago</time>
      </td>
      <td className="mono minor">{repo.example_cwd ?? "—"}</td>
      <td className="full">
        <div className="actions">
          <select
            aria-label={`Add ${repo.git_remote} to project`}
            value={target}
            onChange={(e) => setTarget(e.target.value)}
          >
            <option value="">Add to project ▾</option>
            {live.map((p) => (
              <option key={p.project_id} value={p.slug}>
                {p.name} ({p.slug})
              </option>
            ))}
          </select>
          <button
            type="button"
            className="btn-sm"
            disabled={!target || assign.isPending}
            onClick={() => assign.mutate()}
          >
            Add
          </button>
        </div>
        {assign.error && <p role="alert">{assign.error.message}</p>}
      </td>
    </tr>
  );
}
