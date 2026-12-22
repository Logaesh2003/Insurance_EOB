import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ChatPanel } from "../components/ChatPanel";
import * as api from "../api/client";
import { formatMicrosDollars } from "../lib/format";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  api.setAccessToken(null);
});

function setup(stream: string) {
  api.setAccessToken("test-token");
  const history = vi.spyOn(api.chatApi, "history").mockResolvedValue({ document_id: "doc-1", session_id: null, messages: [] });
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(stream, { headers: { "Content-Type": "text/event-stream" } })));
  const onBudgetUpdated = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const result = render(<QueryClientProvider client={client}><ChatPanel documentId="doc-1" aiRemainingMicros={19_570_000} onBudgetUpdated={onBudgetUpdated} /></QueryClientProvider>);
  return { ...result, onBudgetUpdated, history };
}

describe("chat usage and stream lifecycle", () => {
  it("shows sub-cent charges and refreshes the budget after done", async () => {
    const { onBudgetUpdated, history } = setup('event: token\ndata: {"delta":"Answer"}\n\nevent: done\ndata: {"actual_cost_micros":110}\n\n');
    await waitFor(() => expect(history).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("button", { name: "Why do I owe this amount?" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Last answer: $0.00011");
    await waitFor(() => expect(onBudgetUpdated).toHaveBeenCalledTimes(1));
    expect(history).toHaveBeenCalledTimes(2);
    expect(formatMicrosDollars(430_110)).toBe("$0.43011");
  });

  it("reports truncated streams and still refreshes charged usage", async () => {
    const { onBudgetUpdated } = setup('event: token\ndata: {"delta":"Partial answer"}\n\n');
    fireEvent.click(screen.getByRole("button", { name: "Why do I owe this amount?" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Connection interrupted");
    expect(onBudgetUpdated).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("aborts an in-flight request on unmount", async () => {
    const { unmount } = setup("");
    let requestSignal: AbortSignal | undefined;
    vi.stubGlobal("fetch", vi.fn((_url, options: RequestInit) => new Promise((_resolve, reject) => {
      requestSignal = options.signal as AbortSignal;
      requestSignal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
    })));
    fireEvent.click(screen.getByRole("button", { name: "Why do I owe this amount?" }));
    await waitFor(() => expect(requestSignal).toBeDefined());
    unmount();
    expect(requestSignal?.aborted).toBe(true);
  });

  it("normalizes FastAPI validation errors to readable text", async () => {
    const error = await api.buildApiErrorFromResponse(new Response(JSON.stringify({ detail: [{ msg: "Question must not be blank" }] }), { status: 422 }));
    expect(error.message).toBe("Question must not be blank");
  });

  it("refreshes expired access tokens for the budget profile endpoint", async () => {
    api.setAccessToken("expired");
    const profile = { id: "user-1", quotas: { ai_spent_micros: 430_110 } };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ message: "Expired" }), { status: 401 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ access_token: "renewed", user: profile })))
      .mockResolvedValueOnce(new Response(JSON.stringify(profile)));
    vi.stubGlobal("fetch", fetchMock);
    expect(await api.authApi.me()).toEqual(profile);
    expect(fetchMock.mock.calls[1][0]).toBe("/api/v1/auth/refresh");
    expect(fetchMock.mock.calls[2][1].headers.get("Authorization")).toBe("Bearer renewed");
  });

  it("ends session restoration when the API does not respond", async () => {
    const timeout = new AbortController();
    vi.spyOn(AbortSignal, "timeout").mockReturnValue(timeout.signal);
    vi.stubGlobal("fetch", vi.fn((_url, options: RequestInit) => new Promise((_resolve, reject) => {
      options.signal?.addEventListener("abort", () => reject(new DOMException("Timed out", "TimeoutError")));
    })));
    const refresh = api.refreshSessionToken();
    timeout.abort();
    await expect(refresh).resolves.toBeNull();
    expect(AbortSignal.timeout).toHaveBeenCalledWith(20_000);
  });
});
