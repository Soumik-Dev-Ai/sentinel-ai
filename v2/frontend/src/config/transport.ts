/** Unified HTTP and WebSocket endpoint configuration (T50). */

export interface TransportConfig {
  apiBase: string;
  wsUrl: string;
  mode: "explicit" | "same-origin";
}

function stripTrailingSlash(url: string): string {
  return url.replace(/\/+$/, "");
}

function httpToWs(httpUrl: string): string {
  if (httpUrl.startsWith("https://")) return "wss://" + httpUrl.slice("https://".length);
  if (httpUrl.startsWith("http://")) return "ws://" + httpUrl.slice("http://".length);
  return httpUrl;
}

export interface ResolveEnv {
  apiUrl?: string;
  agentApiUrl?: string;
  wsUrl?: string;
  locationProtocol?: string;
  locationHost?: string;
}

/**
 * Resolve matching HTTP API base and WebSocket `/ws/run` URL from one validated config.
 * Supports explicit remote bases, reverse proxies, and same-origin production/Vite dev proxy.
 */
export function resolveTransportConfig(env?: ResolveEnv): TransportConfig {
  const metaEnv = (import.meta as unknown as { env?: Record<string, string | undefined> }).env ?? {};
  const explicitHttp = stripTrailingSlash(
    String(
      env?.apiUrl ??
        env?.agentApiUrl ??
        metaEnv.VITE_API_URL ??
        metaEnv.VITE_AGENT_API_URL ??
        ""
    ).trim()
  );
  const explicitWs = stripTrailingSlash(
    String(env?.wsUrl ?? metaEnv.VITE_WS_URL ?? "").trim()
  );

  const hasWindow = typeof window !== "undefined";
  const proto = env?.locationProtocol ?? (hasWindow ? window.location.protocol : "http:");
  const host = env?.locationHost ?? (hasWindow ? window.location.host : "localhost:5173");
  if (host === "sentinel-ai-private.vercel.app") {
    const apiBase = "https://soumik041-sentinel-ai.hf.space";
    const wsUrl = `${httpToWs(apiBase)}/ws/run`;
    if ((explicitHttp && explicitHttp !== apiBase) || (explicitWs && explicitWs !== wsUrl)) {
      throw new Error("Unexpected hosted Sentinel endpoint");
    }
    return { apiBase, wsUrl, mode: "explicit" };
  }
  const defaultWsProto = proto === "https:" ? "wss:" : "ws:";

  if (explicitHttp) {
    const wsBase = explicitWs || `${httpToWs(explicitHttp)}/ws/run`;
    return { apiBase: explicitHttp, wsUrl: wsBase, mode: "explicit" };
  }

  return {
    apiBase: "",
    wsUrl: explicitWs || `${defaultWsProto}//${host}/ws/run`,
    mode: explicitWs ? "explicit" : "same-origin",
  };
}

export function getAuthToken(): string | null {
  if (typeof window !== "undefined") {
    return window.localStorage.getItem("sentinel_token");
  }
  return null;
}

export function authHeaders(extra: Record<string, string> = {}): Record<string, string> {
  const token = getAuthToken();
  return token ? { ...extra, Authorization: `Bearer ${token}` } : extra;
}

export function buildWsRunUrl(env?: ResolveEnv): string {
  return resolveTransportConfig(env).wsUrl;
}

export function socketProtocols(): string[] {
  const token = getAuthToken();
  if (!token) return [];
  const encoded = btoa(String.fromCharCode(...new TextEncoder().encode(token)))
    .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  return ["sentinel.v2", `auth.${encoded}`];
}
