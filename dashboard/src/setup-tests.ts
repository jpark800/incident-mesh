import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";
import { navigation, resetAuth } from "./auth";

// Recharts sizes its charts with ResizeObserver, which jsdom lacks.
globalThis.ResizeObserver = class {
  observe() {
    return undefined;
  }
  unobserve() {
    return undefined;
  }
  disconnect() {
    return undefined;
  }
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  resetAuth();
  navigation.redirect = undefined;
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState({}, "", "/");
});
