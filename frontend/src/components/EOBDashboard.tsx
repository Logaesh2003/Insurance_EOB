import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { MessageSquare, Trash2, X } from "lucide-react";
import { BenefitsAndLineItems } from "./BenefitsAndLineItems";
import { ChatPanel } from "./ChatPanel";
import { formatCurrency } from "../lib/format";
import type { DocumentDetail } from "../types/api";

// Lazy-load Recharts analytics module to keep initial bundle lean (bundle-dynamic-imports)
const LazyEOBCharts = lazy(() =>
  import("./EOBCharts").then((mod) => ({ default: mod.EOBCharts }))
);

const chartsFallback = (
  <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
    <div className="h-48 animate-pulse rounded-xl border border-slate-200 bg-white" />
    <div className="h-48 animate-pulse rounded-xl border border-slate-200 bg-white" />
  </div>
);

interface EOBDashboardProps {
  document: DocumentDetail;
  aiRemainingMicros: number;
  onDeleteDocument: (docId: string) => Promise<void>;
  onBudgetUpdated: () => void;
}

const NETWORK_BADGE: Record<string, { label: string; className: string }> = {
  IN_NETWORK: {
    label: "In-Network",
    className: "border-emerald-200 bg-emerald-50 text-emerald-700",
  },
  OUT_OF_NETWORK: {
    label: "Out-of-Network",
    className: "border-rose-200 bg-rose-50 text-rose-700",
  },
  MIXED: {
    label: "Mixed Network",
    className: "border-amber-200 bg-amber-50 text-amber-800",
  },
  UNKNOWN: {
    label: "Network Unspecified",
    className: "border-slate-200 bg-slate-100 text-slate-600",
  },
};

export function EOBDashboard({
  document,
  aiRemainingMicros,
  onDeleteDocument,
  onBudgetUpdated,
}: EOBDashboardProps) {
  const [mobileChatOpen, setMobileChatOpen] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [isDeleting, setIsDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const chatContainerRef = useRef<HTMLDivElement>(null);
  const chatTriggerRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!mobileChatOpen) return;
    const panel = chatContainerRef.current;
    const previousOverflow = window.document.body.style.overflow;
    window.document.body.style.overflow = "hidden";
    panel?.querySelector<HTMLTextAreaElement>("textarea")?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMobileChatOpen(false);
      if (event.key !== "Tab" || !panel) return;
      const controls = Array.from(panel.querySelectorAll<HTMLElement>('button:not(:disabled), textarea:not(:disabled), a[href], [tabindex="0"]')).filter((el) => el.getClientRects().length > 0);
      const first = controls[0];
      const last = controls.at(-1);
      if (event.shiftKey && window.document.activeElement === first) {
        event.preventDefault(); last?.focus();
      } else if (!event.shiftKey && window.document.activeElement === last) {
        event.preventDefault(); first?.focus();
      }
    };
    const desktop = window.matchMedia("(min-width: 1024px)");
    const closeOnDesktop = () => {
      if (desktop.matches) setMobileChatOpen(false);
    };
    desktop.addListener(closeOnDesktop);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.document.body.style.overflow = previousOverflow;
      desktop.removeListener(closeOnDesktop);
      window.removeEventListener("keydown", onKeyDown);
      chatTriggerRef.current?.focus();
    };
  }, [mobileChatOpen]);

  const metrics = document.extracted_metrics;
  const benefits = document.benefits_summary;
  const netBadge =
    NETWORK_BADGE[document.network_status ?? "UNKNOWN"] ?? NETWORK_BADGE.UNKNOWN;

  if (!metrics || !benefits) {
    return (
      <div className="mx-auto max-w-3xl rounded-2xl border border-slate-200 bg-white p-8 text-center">
        <p className="text-sm text-slate-600">
          Structured analysis data is unavailable for this document.
        </p>
      </div>
    );
  }

  const handleConfirmDelete = async () => {
    setIsDeleting(true);
    setDeleteError(null);
    try {
      await onDeleteDocument(document.id);
    } catch {
      setDeleteError("Unable to delete this EOB. Please try again.");
    } finally {
      setIsDeleting(false);
      setConfirmingDelete(false);
    }
  };

  return (
    <div className="mx-auto max-w-[1480px] lg:flex lg:h-[calc(100vh-3.5rem)] lg:supports-[height:100dvh]:h-[calc(100dvh-3.5rem)]">
      {/* Left Main Canvas (~65% scrollable) */}
      <main className="min-w-0 space-y-6 px-4 pt-6 pb-24 [overflow-wrap:anywhere] sm:px-6 lg:flex-1 lg:overflow-y-auto lg:overscroll-contain lg:pb-6 lg:pr-7">
        {deleteError ? <p role="alert" className="text-sm text-rose-700">{deleteError}</p> : null}
        {/* Header Strip */}
        <section className="rounded-xl border border-slate-200 bg-white p-5">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="text-lg font-semibold text-slate-900 sm:text-xl">
                  {document.insurer_name || document.filename}
                </h1>
                <span
                  className={`rounded-full border px-2.5 py-0.5 text-xs font-medium ${netBadge.className}`}
                >
                  {netBadge.label}
                </span>
                <span className="rounded-full border border-slate-200 bg-slate-50 px-2.5 py-0.5 text-xs font-medium text-slate-600">
                  EOB Summary — Not a Bill
                </span>
              </div>

              <div className="mt-2 flex flex-wrap gap-x-5 gap-y-1 text-xs text-slate-600">
                {document.plan_name ? <span>Plan: {document.plan_name}</span> : null}
                {document.claim_number ? (
                  <span className="tabular-nums">Claim #: {document.claim_number}</span>
                ) : null}
                {document.service_date_range ? (
                  <span>Service dates: {document.service_date_range}</span>
                ) : null}
                {document.provider_name ? <span>Provider: {document.provider_name}</span> : null}
              </div>
            </div>

            <div className="flex items-center gap-2">
              {confirmingDelete ? (
                <div className="flex flex-wrap items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 px-2.5 py-1.5 text-xs">
                  <span className="text-rose-800">Delete EOB? (Quota stays used)</span>
                  <button
                    type="button"
                    disabled={isDeleting}
                    onClick={() => void handleConfirmDelete()}
                    className="rounded bg-rose-600 px-2 py-1 font-semibold text-white hover:bg-rose-700 disabled:opacity-50"
                  >
                    {isDeleting ? "Deleting..." : "Confirm"}
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirmingDelete(false)}
                    aria-label="Cancel deletion"
                    className="rounded p-0.5 text-slate-600 hover:bg-white"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  onClick={() => setConfirmingDelete(true)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-medium text-slate-600 transition-colors hover:border-rose-200 hover:bg-rose-50 hover:text-rose-700"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  <span>Delete</span>
                </button>
              )}
            </div>
          </div>
        </section>

        {/* Row 1: 4 KPI Stat Cards */}
        <section
          aria-label="Key claim financials"
          className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4"
        >
          <div className="rounded-xl border border-slate-200 bg-white p-4">
            <div className="text-xs font-medium text-slate-500">Total billed</div>
            <div className="mt-1.5 text-2xl font-semibold tracking-tight text-slate-900 tabular-nums">
              {formatCurrency(metrics.total_billed)}
            </div>
            <div className="mt-1 text-xs text-slate-500 tabular-nums">
              After discount: {formatCurrency(metrics.total_billed - metrics.network_discount)} <span className="font-normal">(billed − discount)</span>
            </div>
          </div>

          <div className="rounded-xl border border-emerald-200/80 bg-emerald-50/40 p-4">
            <div className="text-xs font-medium text-emerald-800">Insurance paid &amp; saved</div>
            <div className="mt-1.5 text-2xl font-semibold tracking-tight text-emerald-700 tabular-nums">
              {formatCurrency(metrics.total_member_savings)}
            </div>
            <div className="mt-1 text-xs text-emerald-800/80 tabular-nums">
              {formatCurrency(metrics.insurance_paid)} paid + {formatCurrency(metrics.network_discount)} discount
            </div>
          </div>

          <div className="rounded-xl border border-amber-200/80 bg-amber-50/40 p-4">
            <div className="text-xs font-medium text-amber-900">Your responsibility</div>
            <div className="mt-1.5 text-2xl font-semibold tracking-tight text-amber-700 tabular-nums">
              {formatCurrency(metrics.patient_responsibility)}
            </div>
            <div className="mt-1 text-xs text-amber-800/80">
              Verify against provider invoice
            </div>
          </div>

          <div className="rounded-xl border border-slate-200 bg-white p-4">
            <div className="text-xs font-medium text-slate-500">Coverage rate</div>
            <div className="mt-1.5 text-2xl font-semibold tracking-tight text-slate-900 tabular-nums">
              {metrics.effective_coverage_pct.toFixed(1)}%
            </div>
            <div className="mt-1 text-xs text-slate-500">
              Combined discount &amp; plan payment
            </div>
          </div>
        </section>

        {/* Row 2: 2 Clean Visualizations */}
        <Suspense fallback={chartsFallback}>
          <LazyEOBCharts metrics={metrics} />
        </Suspense>

        {/* Row 3 & Row 4: Benefits Clarity + Claim Line Items */}
        <BenefitsAndLineItems
          patientResponsibility={metrics.patient_responsibility}
          benefits={benefits}
          lineItems={document.line_items}
        />
      </main>

      {/* Right Docked AI Chat Panel (~35% width on desktop) */}
      {mobileChatOpen ? (
        <button type="button" aria-label="Close chat" tabIndex={-1} onClick={() => setMobileChatOpen(false)} className="fixed inset-0 z-40 bg-slate-900/40 lg:hidden" />
      ) : null}
      <div
        ref={chatContainerRef}
        role={mobileChatOpen ? "dialog" : undefined}
        aria-modal={mobileChatOpen || undefined}
        aria-label="Ask about this EOB"
        className={`${mobileChatOpen ? "fixed inset-y-0 right-0 z-50 block w-full max-w-md" : "hidden"} min-h-0 border-l border-slate-200 lg:static lg:z-auto lg:block lg:h-full lg:w-[35%] lg:max-w-none`}
      >
        <ChatPanel
          documentId={document.id}
          aiRemainingMicros={aiRemainingMicros}
          onBudgetUpdated={onBudgetUpdated}
          onCloseMobile={() => setMobileChatOpen(false)}
        />
      </div>

      {/* Tablet / Mobile Floating Chat Trigger + Slide-over Drawer */}
      <button
        ref={chatTriggerRef}
        type="button"
        onClick={() => setMobileChatOpen(true)}
        className="fixed bottom-5 right-5 z-40 inline-flex items-center gap-2 rounded-full bg-indigo-600 px-4 py-3 text-sm font-semibold text-white shadow-lg transition-colors hover:bg-indigo-700 lg:hidden"
      >
        <MessageSquare className="h-4 w-4" />
        <span>Ask about EOB</span>
      </button>

    </div>
  );
}
