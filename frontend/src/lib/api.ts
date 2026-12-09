import createClient, { type Middleware } from "openapi-fetch";
import type { components, paths } from "../types/api";

export type Schemas = components["schemas"];

/** RFC 9457 problem details returned by every API error. */
export interface Problem {
  type: string;
  title: string;
  status: number;
  detail: string;
  code: string;
  request_id?: string | null;
  errors?: { loc: (string | number)[]; msg: string; type: string }[];
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly problem: Problem;

  constructor(problem: Problem) {
    super(problem.detail || problem.title);
    this.name = "ApiError";
    this.status = problem.status;
    this.code = problem.code;
    this.problem = problem;
  }
}

const CSRF_COOKIE = "dbcl_csrf";
const UNSAFE = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export function readCookie(name: string): string | undefined {
  return document.cookie
    .split("; ")
    .find((c) => c.startsWith(`${name}=`))
    ?.slice(name.length + 1);
}

const csrfMiddleware: Middleware = {
  onRequest({ request }) {
    if (UNSAFE.has(request.method)) {
      const token = readCookie(CSRF_COOKIE);
      if (token) request.headers.set("X-CSRF-Token", decodeURIComponent(token));
    }
    return request;
  },
};

export const api = createClient<paths>({
  baseUrl: typeof window !== "undefined" ? window.location.origin : "http://localhost",
  credentials: "same-origin",
  // Resolve fetch at call time (not import time) so instrumentation and test
  // interceptors installed later are honoured.
  fetch: (request: Request) => globalThis.fetch(request),
});
api.use(csrfMiddleware);

function toProblem(error: unknown, status: number): Problem {
  if (error && typeof error === "object" && "code" in error) return error as Problem;
  return {
    type: "about:blank",
    title: "Request failed",
    status,
    detail: "The server returned an unexpected response.",
    code: "unexpected_response",
  };
}

/** Return data or throw an ApiError carrying the server's problem details. */
export async function unwrap<T>(
  promise: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  const { data, error, response } = await promise;
  if (!response.ok) throw new ApiError(toProblem(error, response.status));
  return data as T;
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const field = error.problem.errors?.[0];
    if (field) return `${field.loc.slice(1).join(".")}: ${field.msg}`;
    return error.message;
  }
  if (error instanceof Error) return error.message;
  return "Something went wrong.";
}
