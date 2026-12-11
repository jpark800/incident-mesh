import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Loading, SLOW_AFTER_MS } from "./status";

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

test("says why loading is slow once it takes a while", () => {
  render(<Loading error={null} />);
  expect(screen.getByRole("status")).toHaveTextContent(/^Loading$/);

  act(() => {
    vi.advanceTimersByTime(SLOW_AFTER_MS - 1);
  });
  expect(screen.getByRole("status")).toHaveTextContent(/^Loading$/);

  act(() => {
    vi.advanceTimersByTime(1);
  });
  expect(screen.getByRole("status")).toHaveTextContent(
    "Still loading. After a quiet period, the first request takes a few seconds.",
  );
});

test("an error replaces the message", () => {
  render(<Loading error={new Error("503 Service Unavailable")} />);
  act(() => {
    vi.advanceTimersByTime(SLOW_AFTER_MS);
  });

  expect(screen.getByRole("alert")).toHaveTextContent(
    "Could not load: 503 Service Unavailable",
  );
});
