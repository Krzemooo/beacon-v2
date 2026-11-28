import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { api, type UnassignedRepo } from "../api/client";
import { useProjects, useRefreshProjects, useUnassignedRepos } from "../queries";
import { ago } from "../sessions";

export function ProjectsView() {
  const query = useProjects();
  const projects = query.data ?? [];
  const live = projects.filter((p) => !p.archived_at);
  const archived = projects.filter((p) => p.archived_at);

  return (
    <section>
      <div className="bar">
        <h2>Projects</h2>
      </div>
      {query.error && <p role="alert">{query.error.message}</p>}
      <NewProjectForm />
      {projects.length === 0 ? (
        <p className="empty">No projects yet. Create one above, then add its repositories.</p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Slug</th>
                <th>Name</th>
                <th>Repos</th>
                <th>Sessions</th>
              </tr>
            </thead>
            <tbody>
              {[...live, ...archived].map((p) => (
                <tr key={p.project_id} className={p.archived_at ? "stale" : undefined}>
                  <td>
                    <Link to={`/projects/${p.slug}`}>{p.slug}</Link>
                    {p.archived_at && <span className="chip chip-stale">archived</span>}
                  </td>
                  <td>{p.name}</td>
                  <td>{p.repos.length}</td>
                  <td>{p.session_count}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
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
      className="panel row-form"
      onSubmit={(event) => {
        event.preventDefault();
        // An empty kb_path means "none": leave it out of the request.
        create.mutate({ slug, name, ...(kbPath ? { kb_path: kbPath } : {}) });
      }}
    >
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
      <button type="submit" disabled={create.isPending}>
        New project
      </button>
      {/* 400 (bad slug) and 409 (taken) belong next to the form, not in a page-level alert. */}
      {create.error && (
        <p className="field-error" role="alert">
          {create.error.message}
        </p>
      )}
    </form>
  );
}

function UnassignedRepos() {
  const repos = useUnassignedRepos().data ?? [];
  return (
    <div className="panel">
      <h2>Unassigned repos</h2>
      {repos.length === 0 ? (
        <p className="empty">Every repository seen so far belongs to a project.</p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Remote</th>
                <th>Sessions</th>
                <th>Last seen</th>
                <th>Example cwd</th>
                <th />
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
      <td className="mono">{repo.git_remote}</td>
      <td>{repo.session_count}</td>
      <td>{ago(repo.last_seen_at)} ago</td>
      <td className="mono">{repo.example_cwd ?? "—"}</td>
      <td>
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
