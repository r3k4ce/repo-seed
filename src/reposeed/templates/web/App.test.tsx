import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import App from "./App";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("renders backend health status", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({
      json: async () => ({ status: "ok", project: "demo" }),
    })) as unknown as typeof fetch,
  );

  render(<App />);

  const status = await screen.findByRole("status");
  expect(status).toHaveAttribute("aria-live", "polite");
  expect(status).toHaveAttribute("aria-atomic", "true");
  expect(await screen.findByText("Backend: demo ok")).toBe(status);
});

test("renders offline status when backend health fails", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => {
      throw new Error("network unavailable");
    }) as unknown as typeof fetch,
  );

  render(<App />);

  const status = await screen.findByRole("status");
  expect(status).toHaveAttribute("aria-live", "polite");
  expect(status).toHaveAttribute("aria-atomic", "true");
  expect(await screen.findByText("Backend: __PROJECT_NAME__ offline")).toBe(status);
});
