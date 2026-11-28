import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { ApiError, api, type Project } from "../api/client";
import { type PathCheck, kbApi } from "../api/kb";
import { StatusChip } from "../components/StatusChip";
import {
  projectKey,
  projectSessionsKey,
  useProject,
  useProjectSessions,
  useRefreshProjects,
} from "../queries";
import { ago } from "../sessions";
import { CurrentTab } from "./project/CurrentTab";
import { DigestPreview } from "./project/DigestPreview";
import { KbCard } from "./project/KbCard";
import { LedgerTab } from "./project/LedgerTab";
import { ReviewQueue } from "./project/ReviewQueue";

// The page's tabs, kept in the URL (?tab=ledger) so a link opens the right one.
const TABS = [
  ["overview", "Overview"],
  ["ledger", "Ledger"],
  ["current", "Current"],
  ["review", "Review"],
  ["digest", "Digest"],
  ["kb", "KB"],
] as const;
type Tab = (typeof TABS)[number][0];

export function ProjectDetailView() {
  const { slug = "" } = useParams();
  const query = useProject(slug);

  if (query.error instanceof ApiError && query.error.status === 404) {
    return (
      <section>
        <p className="empty">
          No project “{slug}”. <Link to="/projects">Back to projects</Link>
        </p>
      </section>
    );
  }
  if (query.error) return <p role="alert">{query.error.message}</p>;
  if (!query.data) return <p className="empty">Loading…</p>;
  return <ProjectDetail project={query.data} />;
}

function ProjectDetail({ project }: { project: Project }) {
  const { slug } = project;
  const archived = project.archived_at !== null;
  const [params, setParams] = useSearchParams();
  const wanted = params.get("tab");
  const tab: Tab = TABS.some(([id]) => id === wanted) ? (wanted as Tab) : "overview";

  return (
    <section>
      <div className="bar">
        <h2>
          <Link to="/projects">Projects</Link> / {project.name}
          {archived && <span className="chip chip-stale">archived</span>}
        </h2>
        <span className="mono">{slug}</span>
      </div>
      <nav aria-label="Project sections">
        {TABS.map(([id, label]) => (
          <button
            key={id}
            type="button"
            className={tab === id ? "tab active" : "tab"}
            aria-current={tab === id ? "page" : undefined}
            onClick={() => setParams(id === "overview" ? {} : { tab: id })}
          >
            {label}
          </button>
        ))}
      </nav>
      {tab === "overview" && (
        <>
          <EditForm project={project} />
          <Repos project={project} />
          <RecentSessions slug={slug} />
          <Lifecycle project={project} archived={archived} />
        </>
      )}
      {tab === "ledger" && <LedgerTab slug={slug} archived={archived} />}
      {tab === "current" && <CurrentTab slug={slug} />}
      {tab === "review" && <ReviewQueue slug={slug} />}
      {tab === "digest" && <DigestPreview slug={slug} />}
      {tab === "kb" && <KbCard slug={slug} />}
    </section>
  );
}

function EditForm({ project }: { project: Project }) {
  const refresh = useRefreshProjects();
  const [name, setName] = useState(project.name);
  const [kbPath, setKbPath] = useState(project.kb_path ?? "");
  // Follow the server after a save or a refetch.
  useEffect(() => {
    setName(project.name);
    setKbPath(project.kb_path ?? "");
  }, [project.name, project.kb_path]);

  const save = useMutation({
    // An empty field means "clear": send null, which the API distinguishes
    // from leaving kb_path out (keep it). `clear` saves that at once.
    mutationFn: (clear: boolean) =>
      api.updateProject(project.slug, clear ? { kb_path: null } : { name, kb_path: kbPath || null }),
    onSuccess: refresh,
  });
  // "Check" asks the KB what is at the path before it is saved.
  const check = useMutation({ mutationFn: () => kbApi.validate(kbPath.trim(), project.slug) });

  return (
    <form
      className="panel row-form"
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate(false);
      }}
    >
      <label>
        Name
        <input value={name} onChange={(e) => setName(e.target.value)} required />
      </label>
      <label>
        KB path
        <input
          value={kbPath}
          onChange={(e) => {
            setKbPath(e.target.value);
            check.reset();
          }}
        />
      </label>
      <button
        type="button"
        disabled={!kbPath.trim() || check.isPending}
        onClick={() => check.mutate()}
      >
        Check
      </button>
      <button type="submit" disabled={save.isPending}>
        Save
      </button>
      <button
        type="button"
        disabled={!project.kb_path || save.isPending}
        onClick={() => save.mutate(true)}
      >
        Clear KB path
      </button>
      {save.error && (
        <p className="field-error" role="alert">
          {save.error.message}
        </p>
      )}
      {check.error && (
        <p className="field-error" role="alert">
          {check.error.message}
        </p>
      )}
      {check.data && <PathCheckResult check={check.data} />}
    </form>
  );
}

function PathCheckResult({ check }: { check: PathCheck }) {
  if (!check.exists) {
    return (
      <p className="field-error" role="status">
        Nothing in the KB at <span className="mono">{check.path}</span>.
      </p>
    );
  }
  return (
    <p className="hint field-note" role="status">
      <span className="mono">{check.path}</span>: {check.pages} pages
      {check.has_decisions ? ", has 30-Decisions/" : ", no 30-Decisions/ yet"}
      {check.template_path ? `, ADR template ${check.template_path}` : ", built-in ADR template"}.
    </p>
  );
}

function Repos({ project }: { project: Project }) {
  const refresh = useRefreshProjects();
  const [remote, setRemote] = useState("");
  const add = useMutation({
    mutationFn: () => api.addRepo(project.slug, remote),
    onSuccess: () => {
      setRemote("");
      return refresh();
    },
  });
  const remove = useMutation({
    mutationFn: (repo: string) => api.removeRepo(project.slug, repo),
    onSuccess: refresh,
  });
  const error = add.error ?? remove.error;

  return (
    <div className="panel">
      <h2>Repositories</h2>
      {project.repos.length === 0 ? (
        <p className="empty">No repositories yet.</p>
      ) : (
        <ul>
          {project.repos.map((repo) => (
            <li key={repo}>
              <span className="mono">{repo}</span>{" "}
              <button
                type="button"
                aria-label={`Remove ${repo}`}
                onClick={() => remove.mutate(repo)}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}
      <form
        className="row-form"
        onSubmit={(event) => {
          event.preventDefault();
          add.mutate();
        }}
      >
        <input
          aria-label="Repository remote"
          placeholder="github.com/owner/repo"
          value={remote}
          onChange={(e) => setRemote(e.target.value)}
          required
        />
        <button type="submit" disabled={add.isPending}>
          Add repository
        </button>
      </form>
      {error && <p role="alert">{error.message}</p>}
    </div>
  );
}

function RecentSessions({ slug }: { slug: string }) {
  const query = useProjectSessions(slug);
  const sessions = (query.data ?? []).slice(0, 10);
  return (
    <div className="panel">
      <h2>Recent sessions</h2>
      {query.error && <p role="alert">{query.error.message}</p>}
      {sessions.length === 0 ? (
        <p className="empty">No sessions in this project yet.</p>
      ) : (
        <div className="table-wrap">
          <table>
            <tbody>
              {sessions.map((s) => (
                <tr key={s.session_id}>
                  <td>
                    <StatusChip status={s.status} />
                  </td>
                  <td>{s.machine}</td>
                  <td className="message">{s.last_message ?? ""}</td>
                  <td>{ago(s.last_event_received_at)} ago</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function Lifecycle({ project, archived }: { project: Project; archived: boolean }) {
  const refresh = useRefreshProjects();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [typed, setTyped] = useState("");
  const toggle = useMutation({
    mutationFn: () =>
      archived ? api.unarchiveProject(project.slug) : api.archiveProject(project.slug),
    onSuccess: refresh,
  });
  const remove = useMutation({
    mutationFn: () => api.deleteProject(project.slug),
    onSuccess: async () => {
      // Leave the page and drop the deleted project's queries before the
      // refresh: otherwise they refetch first and answer 404.
      await navigate("/projects");
      queryClient.removeQueries({ queryKey: projectKey(project.slug) });
      queryClient.removeQueries({ queryKey: projectSessionsKey(project.slug) });
      await refresh();
    },
  });
  const error = toggle.error ?? remove.error;

  return (
    <div className="panel">
      <h2>Danger zone</h2>
      <div className="actions">
        <button type="button" disabled={toggle.isPending} onClick={() => toggle.mutate()}>
          {archived ? "Unarchive" : "Archive"}
        </button>
      </div>
      <form
        className="row-form"
        onSubmit={(event) => {
          event.preventDefault();
          remove.mutate();
        }}
      >
        <label>
          Type <code>{project.slug}</code> to delete the project for good
          <input value={typed} onChange={(e) => setTyped(e.target.value)} />
        </label>
        <button
          type="submit"
          className="danger"
          disabled={typed !== project.slug || remove.isPending}
        >
          Delete project
        </button>
      </form>
      {error && <p role="alert">{error.message}</p>}
    </div>
  );
}
