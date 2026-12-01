import { screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";

test("mounts the app into #root", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(() => new Promise<Response>(() => undefined)),
  );
  document.body.innerHTML = '<div id="root"></div>';

  await import("./main");

  expect(
    await screen.findByRole("heading", { name: "IncidentMesh" }),
  ).toBeInTheDocument();
});
