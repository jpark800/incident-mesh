import { screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";

test("mounts the app into #root", async () => {
  // No config.json, so auth is off; the API never answers.
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      url === "/config.json"
        ? Promise.resolve(new Response(null, { status: 404 }))
        : new Promise<Response>(() => undefined),
    ),
  );
  document.body.innerHTML = '<div id="root"></div>';

  await import("./main");

  expect(
    await screen.findByRole("link", { name: "IncidentMesh" }),
  ).toBeInTheDocument();
});
