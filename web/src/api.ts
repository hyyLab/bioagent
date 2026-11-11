import type {
  AgentEvent, Dataset, EvidenceRecord, Project, ResearchTask, ResultRecord, TableResponse
} from "./types";

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(API_BASE + path, init);
  if (!response.ok) {
    let message = response.statusText;
    try {
      const body = await response.json();
      message = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      // Keep the HTTP status text when the API does not return JSON.
    }
    throw new Error(message || \`Request failed with status \${response.status}\`);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export const api = {
  projects: () => request<Project[]>("/api/projects"),
  createProject: (body: { name: string; description: string; organism: string | null }) =>
    request<Project>("/api/projects", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  datasets: (projectId: string) => request<Dataset[]>(\`/api/projects/\${projectId}/datasets\`),
  upload: async (projectId: string, role: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    form.append("role", role);
    return request<Dataset>(\`/api/projects/\${projectId}/datasets\`, { method: "POST", body: form });
  },
  tasks: (projectId?: string) => request<ResearchTask[]>(\`/api/tasks\${projectId ? \`?project_id=\${projectId}\` : ""}\`),
  task: (taskId: string) => request<ResearchTask>(\`/api/tasks/\${taskId}\`),
  createTask: (body: Record<string, unknown>) =>
    request<ResearchTask>("/api/tasks", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  approve: (taskId: string, approved: boolean, comment: string) =>
    request<ResearchTask>(\`/api/tasks/\${taskId}/approve\`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ approved, comment }) }),
  cancel: (taskId: string) =>
    request<ResearchTask>(`/api/tasks/${taskId}/cancel`, { method: "POST" }),
  retry: (taskId: string) =>
    request<ResearchTask>(`/api/tasks/${taskId}/retry`, { method: "POST" }),
  events: (taskId: string) => request<AgentEvent[]>(\`/api/tasks/\${taskId}/events\`),
  results: (taskId: string) => request<ResultRecord[]>(\`/api/tasks/\${taskId}/results\`),
  evidence: (taskId: string) => request<EvidenceRecord[]>(\`/api/tasks/\${taskId}/evidence\`),
  table: (taskId: string, resultType: string, offset = 0) =>
    request<TableResponse>(\`/api/tasks/\${taskId}/results/table?result_type=\${encodeURIComponent(resultType)}&offset=\${offset}&limit=50\`),
  config: () => request<Record<string, unknown>>("/api/config"),
  health: () => request<Record<string, unknown>>("/api/health")
};
