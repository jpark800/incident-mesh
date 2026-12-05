import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { vi } from "vitest";
import { App } from "@/App";
import { health, settings } from "./fixtures";

export interface Call {
  method: string;
  url: string;
  body: unknown;
  /** The Authorization header, when the request has one. */
  authorization?: string;
}

/** A response for a request, by "METHOD /path" or by "/path" for any method. A Response is
 * returned as it is; anything else as JSON. A function is called with the request body. */
export type Responses = Record<string, unknown>;

/** A request body: JSON as its value, anything else, such as a form, as its text. */
function parse(text: string): unknown {
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text;
  }
}

/** Render the app at `path`, answering its requests from `responses`. Returns the requests made. */
export function renderAt(path: string, responses: Responses = {}): Call[] {
  const answers: Responses = {
    "/api/health": health,
    "/api/settings": settings,
    ...responses,
  };
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const body =
        typeof init?.body === "string"
          ? parse(init.body)
          : init?.body instanceof URLSearchParams
            ? init.body.toString()
            : undefined;
      const authorization = new Headers(init?.headers).get("Authorization");
      calls.push(
        authorization === null
          ? { method, url, body }
          : { method, url, body, authorization },
      );
      let answer = answers[`${method} ${url}`] ?? answers[url];
      if (typeof answer === "function")
        answer = (answer as (b: unknown) => unknown)(body);
      if (answer instanceof Response) return Promise.resolve(answer);
      if (answer instanceof Promise) return answer;
      if (answer === undefined)
        return Promise.resolve(
          Response.json({ detail: "Not Found" }, { status: 404 }),
        );
      return Promise.resolve(Response.json(answer));
    }),
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <App />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return calls;
}

export function error(status: number, detail: string): Response {
  return Response.json({ detail }, { status });
}
