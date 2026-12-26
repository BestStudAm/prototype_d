import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { JobProgress } from "../src/features/JobProgress";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("calls the completion handler once and stops polling after a terminal result", async () => {
  const fetch = vi.fn().mockImplementation(async () => new Response(JSON.stringify({
    id: "job", status: "completed", progress: 100, result: { index_job_id: "next" },
  })));
  vi.stubGlobal("fetch", fetch);
  const client = new QueryClient();
  const done = vi.fn();
  const view = render(<QueryClientProvider client={client}><JobProgress id="job" onDone={done} /></QueryClientProvider>);
  await screen.findByText("Завершено · 100%");
  vi.useFakeTimers();
  await vi.advanceTimersByTimeAsync(1800);
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(done).toHaveBeenCalledTimes(1);
  view.unmount();
  client.clear();
});

it("aborts an in-flight job request when the owner leaves the page", () => {
  const fetch = vi.fn().mockImplementation(() => new Promise(() => {}));
  vi.stubGlobal("fetch", fetch);
  const client = new QueryClient();
  const view = render(<QueryClientProvider client={client}>
    <JobProgress id="job" onDone={vi.fn()} />
  </QueryClientProvider>);
  const signal: AbortSignal = fetch.mock.calls[0][1].signal;
  expect(signal.aborted).toBe(false);
  view.unmount();
  expect(signal.aborted).toBe(true);
  client.clear();
});
