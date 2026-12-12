import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { ApiError, api, type Project } from "../api/client";
import { type PathCheck, kbApi } from "../api/kb";
import { CopyButton } from "../components/CopyButton";
import { FolderIcon, PlusIcon } from "../components/icons";
import { StatusPill } from "../components/StatusPill";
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
import { KnowledgeTab } from "./project/KnowledgeTab";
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
  ["knowledge", "Knowledge"],
] as const;
type Tab = (typeof TABS)[number][0];

export function ProjectDetailView() {
  const { slug = "" } = useParams();
  const query = useProject(slug);

  if (query.error instanceof ApiError && query.error.status === 404) {
    return (
      <section className="page">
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
    <section className="page">
      <div className="page-head">
        <h2>
          <Link to="/projects">Projects</Link> / {project.name}
        </h2>
        <span className="chip chip-project">
          <FolderIcon />
          <span className="mono">{slug}</span>
        </span>
        <CopyButton value={slug} what="project slug" />
        {archived && <span className="chip chip-stale">archived</span>}
      </div>
      <nav className="project-tabs" aria-label="Project sections">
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
        <div className="overview">
          <EditForm project={project} />
          <Repos project={project} />
          <RecentSessions slug={slug} />
          <Lifecycle project={project} archived={archived} />
        </div>
      )}
      {tab === "ledger" && <LedgerTab slug={slug} archived={archived} />}
      {tab === "current" && <CurrentTab slug={slug} />}
      {tab === "review" && <ReviewQueue slug={slug} />}
      {tab === "digest" && <DigestPreview slug={slug} />}
      {tab === "kb" && <KbCard slug={slug} />}
      {tab === "knowledge" && <KnowledgeTab slug={slug} />}
    </section>
  );
}

function EditForm({ project }: { project: Project }) {
  const refresh = useRefreshProjects();
  const [name, setName] = useState(project.name);
  const [kbPath, setKbPath] = useState(project.kb_path ?? "");
  const [guidelines, setGuidelines] = useState(project.review_guidelines ?? "");
  // Follow the server after a save or a refetch.
  useEffect(() => {
    setName(project.name);
    setKbPath(project.kb_path ?? "");
    setGuidelines(project.review_guidelines ?? "");
  }, [project.name, project.kb_path, project.review_guidelines]);

  const save = useMutation({
    // An empty field means "clear": send null, which the API distinguishes
    // from leaving kb_path out (keep it). `clear` saves that at once.
    mutationFn: (clear: boolean) =>
      api.updateProject(
        project.slug,
        clear
          ? { kb_path: null }
          : { name, kb_path: kbPath || null, review_guidelines: guidelines.trim() ? guidelines : null },
      ),
    onSuccess: refresh,
  });
  // "Check" asks the KB what is at the path before it is saved.
  const check = useMutation({ mutationFn: () => kbApi.validate(kbPath.trim(), project.slug) });

  return (
    <form
      className="card"
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate(false);
      }}
    >
      <div className="card-header">
        <h2 className="card-title">Details</h2>
      </div>
      <div className="form-grid">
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
      </div>
      <label>
        Review guidelines
        <textarea
          value={guidelines}
          onChange={(e) => setGuidelines(e.target.value)}
          maxLength={20000}
          rows={6}
        />
      </label>
      <p className="hint">
        What the review model checks a pull request against. Empty uses the built-in guidelines.
      </p>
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
      <div className="card-footer">
        <button type="submit" className="btn-primary" disabled={save.isPending}>
          Save
        </button>
        <button
          type="button"
          disabled={!kbPath.trim() || check.isPending}
          onClick={() => check.mutate()}
        >
          Check
        </button>
        <button
          type="button"
          className="btn-ghost"
          disabled={!project.kb_path || save.isPending}
          onClick={() => save.mutate(true)}
        >
          Clear KB path
        </button>
      </div>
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
    <div className="card">
      <div className="card-header">
        <h2 className="card-title">Repositories</h2>
        {project.repos.length > 0 && <span className="kicker">{project.repos.length}</span>}
      </div>
      {project.repos.length === 0 ? (
        <p className="empty">No repositories yet. Add the remote of one below.</p>
      ) : (
        <ul className="repo-list">
          {project.repos.map((repo) => (
            <li key={repo}>
              <span className="mono">{repo}</span>
              <button
                type="button"
                className="btn-danger btn-sm"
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
          <PlusIcon />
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
    <div className="card overview-wide">
      <div className="card-header">
        <h2 className="card-title">Recent sessions</h2>
      </div>
      {query.error && <p role="alert">{query.error.message}</p>}
      {sessions.length === 0 ? (
        <p className="empty">No sessions in this project yet.</p>
      ) : (
        <div className="table-wrap">
          <table className="stack">
            <thead>
              <tr>
                <th>State</th>
                <th>Machine</th>
                <th>Last message</th>
                <th>Seen</th>
              </tr>
            </thead>
            <tbody>
              {sessions.map((s) => (
                <tr key={s.session_id}>
                  <td className="corner">
                    <StatusPill status={s.status} />
                  </td>
                  <td className="inline">{s.machine}</td>
                  <td className="cell-message head">{s.last_message ?? ""}</td>
                  <td className="inline">
                    <time dateTime={s.last_event_received_at}>
                      {ago(s.last_event_received_at)} ago
                    </time>
                  </td>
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
    <div className="card danger-zone overview-wide">
      <div className="card-header">
        <h2 className="card-title">Danger zone</h2>
      </div>
      <div className="danger-row">
        <p className="hint">
          {archived
            ? "This project is archived: its ledger is read-only. Nothing has been deleted."
            : "Archiving makes the project's ledger read-only and stops it taking repositories. Nothing is deleted."}
        </p>
        <button type="button" disabled={toggle.isPending} onClick={() => toggle.mutate()}>
          {archived ? "Unarchive" : "Archive"}
        </button>
      </div>
      <form
        className="danger-row"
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
          className="btn-danger confirm"
          disabled={typed !== project.slug || remove.isPending}
        >
          Delete project
        </button>
      </form>
      {error && <p role="alert">{error.message}</p>}
    </div>
  );
}
