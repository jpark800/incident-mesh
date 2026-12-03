import { screen, within } from "@testing-library/react";
import { expect, test } from "vitest";
import { evals } from "@/test/fixtures";
import { renderAt } from "@/test/render";

test("compares models, with cost per 1,000 incidents", async () => {
  renderAt("/evals", { "/api/evals": evals });

  const [name] = await screen.findAllByText("gpt-6-luna-low-embeddings");
  const row = name.closest("tr");
  expect(row).not.toBeNull();
  const cells = within(row as HTMLElement);
  expect(cells.getByText("$1.80")).toBeInTheDocument();
  expect(cells.getByText("18 of 20")).toBeInTheDocument();
  expect(cells.getByText("6.4 s")).toBeInTheDocument();
  expect(
    screen.getByRole("heading", { name: "Root cause and retrieval" }),
  ).toBeInTheDocument();
  expect(screen.getByText("traffic-surge-checkout")).toBeInTheDocument();
  expect(screen.getByText("60%")).toBeInTheDocument();
  expect(screen.getByText("Validated")).toBeInTheDocument();
  expect(screen.getByText("Not validated")).toBeInTheDocument();
  expect(
    screen.getByText("checked 2026-12-02", { exact: false }),
  ).toBeInTheDocument();
});

test("says how to fill the page when no comparison has run", async () => {
  renderAt("/evals", {
    "/api/evals": { comparison: null, judge_validation: null },
  });

  expect(
    await screen.findByText("No model comparison yet.", { exact: false }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("heading", { name: "Explanation judge" }),
  ).not.toBeInTheDocument();
});
