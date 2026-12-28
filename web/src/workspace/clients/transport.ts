import { workspaceLiveClient } from "../../process/live/workspace";
let serviceToken = "";
let session = 0;
/** A cache discriminator only. Identity and permissions come from the server. */
export const serviceSession = () => session;
export function setServiceToken(value: string) {
  session++;
  serviceToken = value;
}

export function authHeaders(): Record<string, string> {
  return serviceToken ? { Authorization: `Bearer ${serviceToken}` } : {};
}

/** The live builder's client for one project, with the service token on every call. */
export const liveClient = (projectId: string) =>
  workspaceLiveClient(projectId, { headers: authHeaders });

export async function request<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(`/api/workspace${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json", ...authHeaders() },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  return readJson<T>(response);
}

export async function readJsonObject(
  source: File | Record<string, unknown>,
  label: string,
): Promise<Record<string, unknown>> {
  const payload: unknown =
    source instanceof File ? JSON.parse(await source.text()) : source;
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    throw new Error(`Choose a ${label} JSON object.`);
  }
  return payload as Record<string, unknown>;
}

export async function send<T>(path: string, init: RequestInit): Promise<T> {
  const headers = new Headers(init.headers);
  for (const [name, value] of Object.entries(authHeaders()))
    headers.set(name, value);
  return readJson<T>(
    await fetch(`/api/workspace${path}`, { ...init, headers }),
  );
}

/** A project file path with each segment encoded, slashes kept. */
export const filePath = (path: string) =>
  path.split("/").map(encodeURIComponent).join("/");

/** A failed call. `issues` holds the server's plain-word problems (409 import, 422 what-if). */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly issues: unknown[] = [],
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export async function readJson<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    const detail = payload?.detail;
    const issues = Array.isArray(payload?.issues)
      ? payload.issues
      : Array.isArray(detail?.issues)
        ? detail.issues
        : [];
    throw new ApiError(
      typeof detail === "string"
        ? detail
        : typeof detail?.message === "string"
          ? detail.message
          : Array.isArray(detail)
            ? detail.map((item: { msg: string }) => item.msg).join("; ")
            : typeof payload?.message === "string"
              ? payload.message
              : issues[0]?.words
                ? String(issues[0].words)
                : `Request failed (${response.status}). Please try again.`,
      response.status,
      issues,
    );
  }
  return response.json() as Promise<T>;
}

export function download(
  name: string,
  content: string | Blob,
  type = "application/json",
) {
  const url = URL.createObjectURL(
    content instanceof Blob ? content : new Blob([content], { type }),
  );
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Fetch protected files through the same in-memory credentials as JSON queries. */
export async function downloadArtifact(
  path: string,
  name: string,
  type: "application/json" | "application/zip" | "text/html",
) {
  if (!path.startsWith("/api/workspace/"))
    throw new Error("Invalid artifact URL.");
  const response = await fetch(path, {
    headers: authHeaders(),
    redirect: "error",
  });
  if (!response.ok) await readJson(response);
  if (response.headers.get("content-type")?.split(";")[0].trim() !== type)
    throw new Error("The file format did not match the requested export.");
  download(name, await response.blob());
}
