export type Project = { id: string; repository: string };
export type Preview = {
  id: string;
  project_id: string;
  sha: string;
  pull_request_number: number | null;
  state: string;
  desired_state: "ACTIVE" | "SUSPENDED" | "DELETED";
  requested_at: string;
  expires_at: string;
  endpoints: Record<string, string>;
  reason_code: string | null;
};
export type PreviewPage = { items: Preview[]; next_cursor: string | null };
export type AuditEvent = {
  id: string;
  actor: string;
  action: string;
  target: string;
  created_at: string;
};

export async function api<T>(token: string, path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set("Authorization", `Bearer ${token}`);
  if (options.body) headers.set("Content-Type", "application/json");
  const response = await fetch(`/api/v1${path}`, { ...options, headers, cache: "no-store" });
  if (!response.ok) {
    const body: { detail?: unknown } = await response.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail : `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

export async function previewLogs(
  token: string, id: string, signal: AbortSignal,
): Promise<Array<{ service: string; log: string }>> {
  const response = await fetch(`/api/v1/builds/${id}/logs`, {
    headers: { Authorization: `Bearer ${token}` }, signal, cache: "no-store",
  });
  if (!response.ok) throw new Error(`Logs unavailable (${response.status})`);
  const text = await response.text();
  return text.split("\n").filter((line) => line.startsWith("data: ") && line !== "data: {}")
    .map((line) => JSON.parse(line.slice(6)) as { service: string; log: string });
}
