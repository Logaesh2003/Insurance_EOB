import { cleanup, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { WorkspacePage } from "../pages/WorkspacePage";
import { documentsApi } from "../api/client";

vi.mock("../hooks/useAuth", () => ({ useAuth: () => ({
  user: { id: "user", username: "tester", quotas: { documents_used: 0, documents_limit: 3, ai_spent_micros: 0, ai_reserved_micros: 0, ai_budget_limit_micros: 20_000_000, ai_remaining_micros: 20_000_000 } },
  refreshUser: vi.fn(), signOut: vi.fn(),
}) }));

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("offers retry when document loading fails", async () => {
  vi.spyOn(documentsApi, "list").mockRejectedValue(new Error("Offline"));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><WorkspacePage /></QueryClientProvider>);
  expect(await screen.findByRole("alert")).toHaveTextContent("Unable to load your documents");
  expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
});
