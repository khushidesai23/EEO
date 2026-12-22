import { useEffect, useState, type FormEvent } from "react";
import { createRoot } from "react-dom/client";
import { api, previewLogs, type AuditEvent, type Preview, type PreviewPage, type Project } from "./api";
import "./style.css";

type Log = { service: string; log: string };
const emptyPage: PreviewPage = { items: [], next_cursor: null };
const message = (error: unknown) => error instanceof Error ? error.message : "Request failed";

function App() {
  const [token, setToken] = useState("");
  const [draftToken, setDraftToken] = useState("");
  const [projects, setProjects] = useState<Project[]>([]);
  const [project, setProject] = useState("");
  const [page, setPage] = useState<PreviewPage>(emptyPage);
  const [audit, setAudit] = useState<AuditEvent[]>([]);
  const [selected, setSelected] = useState("");
  const [logs, setLogs] = useState<Log[]>([]);
  const [loadingLogs, setLoadingLogs] = useState(false);
  const [filter, setFilter] = useState("");
  const [feedback, setFeedback] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [create, setCreate] = useState(false);
  const [sha, setSha] = useState("");
  const [manifest, setManifest] = useState("");
  const [confirm, setConfirm] = useState("");
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    if (!token || !project) return;
    const controller = new AbortController();
    setLoading(true);
    void Promise.all([
      api<PreviewPage>(token, `/projects/${project}/environments`, { signal: controller.signal }),
      api<AuditEvent[]>(token, `/projects/${project}/audit`, { signal: controller.signal }),
    ]).then(([next, events]) => {
      if (controller.signal.aborted) return;
      setPage(next);
      setAudit(events);
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setFeedback(message(error));
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [token, project, refresh]);

  useEffect(() => {
    setLogs([]);
    if (!token || !selected) return;
    const controller = new AbortController();
    setLoadingLogs(true);
    void previewLogs(token, selected, controller.signal).then((result) => {
      if (!controller.signal.aborted) setLogs(result);
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setFeedback(message(error));
    }).finally(() => {
      if (!controller.signal.aborted) setLoadingLogs(false);
    });
    return () => controller.abort();
  }, [token, selected]);

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setFeedback("");
    try {
      const available = await api<Project[]>(draftToken, "/projects");
      setProjects(available);
      setProject(available[0]?.id ?? "");
      setToken(draftToken);
      setDraftToken("");
    } catch (error) {
      setFeedback(message(error));
    } finally {
      setBusy(false);
    }
  }

  function selectProject(value: string) {
    setPage(emptyPage);
    setAudit([]);
    setSelected("");
    setConfirm("");
    setFeedback("");
    setProject(value);
  }

  async function mutate(method: string, path: string, body?: unknown) {
    setBusy(true);
    setFeedback("");
    try {
      const result = await api<Preview>(token, path, {
        method,
        headers: { "Idempotency-Key": crypto.randomUUID() },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      setCreate(false);
      setConfirm("");
      setSelected(result.id);
      setFeedback("Preview request saved.");
      setRefresh((previous) => previous + 1);
    } catch (error) {
      setFeedback(message(error));
    } finally {
      setBusy(false);
    }
  }

  function createPreview(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    try {
      const config: unknown = JSON.parse(manifest);
      void mutate("POST", `/projects/${project}/environments`, { sha, config });
    } catch {
      setFeedback("Enter a valid JSON deployment manifest.");
    }
  }

  async function more() {
    if (!page.next_cursor) return;
    setBusy(true);
    try {
      const next = await api<PreviewPage>(
        token, `/projects/${project}/environments?cursor=${page.next_cursor}`,
      );
      setPage((previous) => ({ items: [...previous.items, ...next.items], next_cursor: next.next_cursor }));
    } catch (error) {
      setFeedback(message(error));
    } finally {
      setBusy(false);
    }
  }

  const preview = page.items.find((item) => item.id === selected);
  const visible = page.items.filter((item) =>
    `${item.state} ${item.sha} ${item.pull_request_number ?? "manual"}`.includes(filter.toLowerCase()),
  );
  return <>
    <header className="top">
      <a className="wordmark" href="/" aria-label="EEO home">EEO</a>
      <span>Preview environments</span>
      {token && <button className="secondary signout" disabled={busy} onClick={() => {
        setToken(""); setProjects([]); selectProject(""); setCreate(false); setLogs([]);
      }}>Sign out</button>}
    </header>
    {!token ? <main className="login panel">
      <h1>Sign in</h1>
      <p>Use an API access token issued for EEO or the token configured for local development.</p>
      <form onSubmit={(event) => void signIn(event)}>
        <label htmlFor="token">Access token</label>
        <input id="token" type="password" autoComplete="off" required value={draftToken}
          onChange={(event) => setDraftToken(event.target.value)} />
        <button disabled={busy}>Sign in</button>
      </form>
      {feedback && <p role="alert">{feedback}</p>}
    </main> : <main className="workspace">
      <aside className="projects" aria-label="Projects">
        <h2>Projects</h2>
        {!projects.length && <p>No project memberships.</p>}
        {projects.map((item) => <button key={item.id} className="project"
          disabled={busy} aria-pressed={project === item.id}
          onClick={() => selectProject(item.id)}>{item.repository}</button>)}
      </aside>
      <section className="content">
        <div className="heading">
          <div><h1>Environments</h1><p>{projects.find((item) => item.id === project)?.repository}</p></div>
          {project && <div className="actions">
            <button className="secondary" disabled={busy || loading}
              onClick={() => setRefresh((previous) => previous + 1)}>Refresh</button>
            <button disabled={busy} onClick={() => setCreate(!create)}>{create ? "Cancel" : "New preview"}</button>
          </div>}
        </div>
        {feedback && <p className="notice" role="status">{feedback}</p>}
        {create && project && <form className="panel creation" onSubmit={createPreview}>
          <h2>Deploy prebuilt images</h2>
          <label htmlFor="sha">Commit SHA</label>
          <input id="sha" required pattern="[a-f0-9]{40}" value={sha}
            onChange={(event) => setSha(event.target.value)} />
          <label htmlFor="manifest">Deployment manifest (JSON)</label>
          <textarea id="manifest" required rows={7} value={manifest}
            onChange={(event) => setManifest(event.target.value)} />
          <button disabled={busy}>Deploy preview</button>
        </form>}
        {project && <section className="panel listing" aria-label="Preview list">
          <label htmlFor="filter">Filter loaded previews</label>
          <input id="filter" value={filter} onChange={(event) => setFilter(event.target.value)}
            placeholder="State, SHA, or PR number" />
          {loading && <p role="status">Loading previews…</p>}
          {!loading && !visible.length && <p>No matching previews.</p>}
          {!!visible.length && <div className="table-wrap"><table>
            <thead><tr><th>Source</th><th>Commit</th><th>Status</th><th>Expires</th></tr></thead>
            <tbody>{visible.map((item) => <tr key={item.id} data-selected={selected === item.id}>
              <td><button className="link" onClick={() => { setConfirm(""); setSelected(item.id); }}>
                {item.pull_request_number ? `PR #${item.pull_request_number}` : "Manual"}
              </button></td>
              <td><code>{item.sha.slice(0, 12)}</code></td>
              <td><span className={`state ${item.state}`}>{item.state}</span></td>
              <td>{new Date(item.expires_at).toLocaleString()}</td>
            </tr>)}</tbody>
          </table></div>}
          {page.next_cursor && <button className="secondary" disabled={busy}
            onClick={() => void more()}>Load more</button>}
        </section>}
        {preview && <section className="panel details">
          {preview.reason_code && <p role="status">{preview.reason_code === "capacity_wait"
            ? "Waiting for available capacity."
            : "This preview exceeds the configured capacity."}</p>}
          <div className="heading">
            <div><h2>Preview details</h2><code>{preview.sha}</code></div>
            <div className="actions">
              {preview.state === "ready" && preview.desired_state === "ACTIVE" &&
                <button disabled={busy} onClick={() => void mutate(
                  "POST", `/environments/${preview.id}/suspend`,
                )}>Suspend</button>}
              {preview.state === "suspended" && preview.desired_state === "SUSPENDED" &&
                <button disabled={busy} onClick={() => void mutate(
                  "POST", `/environments/${preview.id}/resume`,
                )}>Resume</button>}
              {preview.state === "failed" && preview.desired_state === "ACTIVE" &&
                <button disabled={busy} onClick={() => void mutate(
                  "POST", `/environments/${preview.id}/retry`,
                )}>Retry</button>}
              {preview.desired_state !== "DELETED" && preview.state !== "closed" &&
                <button className="secondary danger" disabled={busy}
                  onClick={() => setConfirm(preview.id)}>Delete preview</button>}
            </div>
          </div>
          {confirm === preview.id && <div className="notice">
            <p>Delete this preview and its temporary database?</p>
            <div className="actions">
              <button className="secondary" onClick={() => setConfirm("")}>Cancel</button>
              <button disabled={busy} onClick={() => void mutate(
                "DELETE", `/environments/${preview.id}`,
              )}>Confirm deletion</button>
            </div>
          </div>}
          {Object.entries(preview.endpoints).map(([name, url]) => <p key={name}>
            <a href={url} target="_blank" rel="noreferrer">{name}</a>
          </p>)}
          <h3>Build logs</h3>
          {loadingLogs ? <p>Loading logs…</p> : logs.length
            ? logs.map((item) => <pre key={item.service}>{item.log}</pre>)
            : <p>No build logs for this preview.</p>}
        </section>}
        {project && <section className="panel details">
          <h2>Recent activity</h2>
          {audit.length ? <ul className="audit">{audit.map((item) => <li key={item.id}>
            <strong>{item.action}</strong> <span>{item.actor}</span>
            <time dateTime={item.created_at}>{new Date(item.created_at).toLocaleString()}</time>
          </li>)}</ul> : <p>No audit events.</p>}
        </section>}
      </section>
    </main>}
  </>;
}

createRoot(document.getElementById("root")!).render(<App />);
