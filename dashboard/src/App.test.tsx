import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { App } from "./App";

function renderApp(response: Promise<Response>) {
  vi.stubGlobal(
    "fetch",
    vi.fn(() => response),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <App />
    </QueryClientProvider>,
  );
}

test("shows the backend as healthy with its profile and sources", async () => {
  renderApp(
    Promise.resolve(
      Response.json({
        status: "ok",
        profile: "local",
        sources: ["alertmanager", "legacy-monitor"],
      }),
    ),
  );

  expect(await screen.findByText("Healthy")).toBeInTheDocument();
  expect(screen.getByText("local")).toBeInTheDocument();
  expect(screen.getByText("alertmanager")).toBeInTheDocument();
  expect(screen.getByText("legacy-monitor")).toBeInTheDocument();
});

test("shows the backend as unreachable when the health check fails", async () => {
  renderApp(Promise.resolve(new Response("Bad gateway", { status: 502 })));

  expect(await screen.findByText("Unreachable")).toBeInTheDocument();
  expect(screen.getByText("npm run dev")).toBeInTheDocument();
});

test("shows the check in progress until the backend answers", () => {
  renderApp(new Promise<Response>(() => undefined));

  expect(screen.getByText("Checking")).toBeInTheDocument();
});
