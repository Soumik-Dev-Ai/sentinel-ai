import { authHeaders, resolveTransportConfig } from "../config/transport";

const getBase = (): string => resolveTransportConfig().apiBase;

async function fetchJson<T = any>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${getBase()}${path}`, {
    cache: "no-store",
    ...init,
    headers: authHeaders(
      (init?.headers as Record<string, string> | undefined) ?? {}
    ),
  });
  if (!res.ok) {
    throw new Error(`Request failed (${res.status})`);
  }
  return res.json() as Promise<T>;
}

export async function runEvaluation(customGoals?: any) {
  return fetchJson(`/api/evaluations/run`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ custom_goals: customGoals || null }),
  });
}

export async function getEvaluationStatus() {
  return fetchJson(`/api/evaluations/status?compact=true`);
}

export async function listEvaluations() {
  return fetchJson(`/api/evaluations`);
}

export async function getEvaluationDetails(runName: string) {
  return fetchJson(`/api/evaluations/${encodeURIComponent(runName)}`);
}

export async function getRunHistory(limit = 50, offset = 0) {
  return fetchJson(`/api/history?limit=${limit}&offset=${offset}`);
}
