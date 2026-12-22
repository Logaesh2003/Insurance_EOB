import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";
import * as apiClient from "../api/client";
import { BenefitsAndLineItems } from "../components/BenefitsAndLineItems";
import { TopBar } from "../components/TopBar";
import { AuthPage } from "../pages/AuthPage";
import { AuthProvider } from "../hooks/useAuth";
import type { DocumentSummary, UserProfile } from "../types/api";

const sampleUser: UserProfile = {
  id: "u-1",
  username: "alex_member",
  created_at: "2026-01-10T00:00:00Z",
  quotas: {
    documents_used: 3,
    documents_limit: 3,
    ai_spent_micros: 1_250_000,
    ai_reserved_micros: 0,
    ai_budget_limit_micros: 20_000_000,
    ai_remaining_micros: 18_750_000,
  },
};

const sampleDocs: DocumentSummary[] = [
  {
    id: "d-1",
    filename: "claim-1.pdf",
    sha256_hash: "a".repeat(64),
    file_size_bytes: 120_000,
    page_count: 2,
    status: "READY",
    error_message: null,
    insurer_name: "BlueCross PPO",
    plan_name: "Gold 1500",
    claim_number: "CLM-42",
    statement_date: "2026-01-15",
    service_date_range: "2026-01-04",
    provider_name: "City Medical",
    network_status: "IN_NETWORK",
    created_at: "2026-01-15T10:00:00Z",
    updated_at: "2026-01-15T10:01:00Z",
  },
];

describe("ClarityEOB UI components", () => {
  it("renders quota pills and disables Upload new EOB when 3/3 reached", () => {
    render(
      <TopBar
        user={sampleUser}
        documents={sampleDocs}
        activeDocumentId="d-1"
        onSelectDocument={vi.fn()}
        onNavigateUpload={vi.fn()}
        onSignOut={vi.fn()}
      />
    );

    expect(screen.getByText("Docs: 3 / 3")).toBeInTheDocument();
    expect(screen.getByText("AI Budget: $1.25 / $20.00")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /BlueCross PPO/i }));
    const uploadBtn = screen.getByRole("button", { name: /Upload limit reached \(3\/3\)/i });
    expect(uploadBtn).toBeDisabled();
  });

  it("expands claim line items to display remark code explanation", () => {
    render(
      <BenefitsAndLineItems
        patientResponsibility={120}
        benefits={{
          plain_english_summary: "Your preventive lab work was covered in full.",
          key_benefits_applied: [
            {
              title: "In-network negotiated reduction",
              description: "Provider reduced billed charges under your PPO contract.",
              amount_saved: 310,
            },
          ],
          why_you_owe_breakdown: [
            {
              component: "Annual deductible",
              amount: 120,
              explanation: "Applied to your remaining 2026 deductible.",
            },
          ],
          alerts_and_action_items: [],
        }}
        lineItems={[
          {
            id: "li-1",
            line_number: 1,
            service_date: "2026-01-04",
            cpt_code: "99214",
            description: "Outpatient consultation",
            billed_amount: 430,
            allowed_amount: 180,
            insurance_paid: 60,
            deductible_amount: 120,
            copay_amount: 0,
            coinsurance_amount: 0,
            patient_responsibility: 120,
            status: "PARTIAL",
            remark_code: "CO-45",
            remark_explanation: "Charge exceeds maximum allowable fee schedule.",
            page_number: 1,
          },
        ]}
      />
    );

    expect(screen.queryByText(/Items to double-check/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/CO-45/)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Outpatient consultation/i }));
    expect(screen.getByText(/Remark CO-45:/i)).toBeInTheDocument();
    expect(screen.getByText(/maximum allowable fee schedule/i)).toBeInTheDocument();
  });

  it("shows password strength indicator on signup mode", async () => {
    vi.spyOn(apiClient, "refreshSessionToken").mockResolvedValueOnce(null);
    const qc = new QueryClient();
    render(
      <QueryClientProvider client={qc}>
        <AuthProvider>
          <MemoryRouter>
            <AuthPage mode="register" />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>
    );

    const pwdInput = await screen.findByLabelText("Password");
    fireEvent.change(pwdInput, { target: { value: "StrongPass123!" } });
    await waitFor(() => {
      expect(screen.getByText(/Password strength:/i)).toBeInTheDocument();
      expect(screen.getByText("Strong")).toBeInTheDocument();
    });
  });
});
