import { Fragment, memo, useCallback, useState } from "react";
import { AlertTriangle, CheckCircle2, ChevronDown, ChevronRight, Info, ReceiptText } from "lucide-react";
import { formatCurrency } from "../lib/format";
import type { BenefitsSummary, EOBLineItem } from "../types/api";

interface BenefitsAndLineItemsProps {
  patientResponsibility: number;
  benefits: BenefitsSummary;
  lineItems: EOBLineItem[];
}

const LINE_STATUS_STYLE: Record<string, string> = {
  COVERED: "border-emerald-200 bg-emerald-50 text-emerald-700",
  PARTIAL: "border-amber-200 bg-amber-50 text-amber-800",
  DENIED: "border-rose-200 bg-rose-50 text-rose-700",
};

const LINE_STATUS_LABEL: Record<string, string> = {
  COVERED: "Covered",
  PARTIAL: "Partial",
  DENIED: "Denied",
};

export const BenefitsAndLineItems = memo(function BenefitsAndLineItems({
  patientResponsibility,
  benefits,
  lineItems,
}: BenefitsAndLineItemsProps) {
  const [expandedIds, setExpandedIds] = useState<Set<string>>(() => new Set());

  const toggleRow = useCallback((id: string) => {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  }, []);

  const hasAlerts = benefits.alerts_and_action_items.length > 0;

  return (
    <div className="space-y-6">
      {/* Row 3: Plain-English Benefits & Clarity */}
      <section className="space-y-4">
        <div className="rounded-xl border border-slate-200 bg-white p-5 sm:p-6">
          <h2 className="text-base font-semibold text-slate-900">Plain-English summary</h2>
          <p className="mt-2 max-w-[72ch] text-sm leading-relaxed text-slate-700">
            {benefits.plain_english_summary}
          </p>
        </div>

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {/* What Your Plan Covered */}
          <div className="rounded-xl border border-slate-200 border-l-4 border-l-emerald-500 bg-white p-5">
            <div className="flex items-center gap-2">
              <CheckCircle2 className="h-4 w-4 text-emerald-600" />
              <h3 className="text-sm font-semibold text-slate-900">
                What your plan covered (Your benefits)
              </h3>
            </div>
            {benefits.key_benefits_applied.length === 0 ? (
              <p className="mt-3 text-sm text-slate-600">
                No itemized benefit credits were listed on this statement.
              </p>
            ) : (
              <ul className="mt-3 space-y-3">
                {benefits.key_benefits_applied.map((item, idx) => (
                  <li key={`${item.title}-${idx}`} className="text-sm">
                    <div className="flex items-baseline justify-between gap-2">
                      <span className="font-medium text-slate-900">{item.title}</span>
                      {item.amount_saved !== null && item.amount_saved > 0 ? (
                        <span className="shrink-0 font-semibold text-emerald-700 tabular-nums">
                          +{formatCurrency(item.amount_saved)}
                        </span>
                      ) : null}
                    </div>
                    <p className="mt-0.5 max-w-[68ch] text-xs leading-relaxed text-slate-600">
                      {item.description}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </div>

          {/* Why You Owe $X */}
          <div className="rounded-xl border border-slate-200 border-l-4 border-l-amber-500 bg-white p-5">
            <div className="flex items-center gap-2">
              <ReceiptText className="h-4 w-4 text-amber-600" />
              <h3 className="text-sm font-semibold text-slate-900 tabular-nums">
                Why you owe {formatCurrency(patientResponsibility)}
              </h3>
            </div>
            {benefits.why_you_owe_breakdown.length === 0 ? (
              <p className="mt-3 text-sm text-slate-600">
                {patientResponsibility <= 0
                  ? "You owe $0.00 because your plan covered the full allowed balance."
                  : "Your out-of-pocket total reflects deductible, copay, or coinsurance applied by your plan."}
              </p>
            ) : (
              <ul className="mt-3 space-y-3">
                {benefits.why_you_owe_breakdown.map((item, idx) => (
                  <li key={`${item.component}-${idx}`} className="text-sm">
                    <div className="flex items-baseline justify-between gap-2">
                      <span className="font-medium text-slate-900">{item.component}</span>
                      <span className="shrink-0 font-semibold text-amber-700 tabular-nums">
                        {formatCurrency(item.amount)}
                      </span>
                    </div>
                    <p className="mt-0.5 max-w-[68ch] text-xs leading-relaxed text-slate-600">
                      {item.explanation}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>

        {/* Items to Double-Check / Alerts (shown only if alerts/denials exist) */}
        {hasAlerts ? (
          <div className="rounded-xl border border-rose-200 bg-rose-50/70 p-5">
            <div className="flex items-center gap-2">
              <AlertTriangle className="h-4 w-4 text-rose-600" />
              <h3 className="text-sm font-semibold text-rose-950">
                Items to double-check
              </h3>
            </div>
            <div className="mt-3 space-y-3">
              {benefits.alerts_and_action_items.map((alert, idx) => {
                const isInfo = alert.severity === "info";
                return (
                  <div
                    key={`${alert.title}-${idx}`}
                    className="rounded-lg border border-rose-200/80 bg-white p-3.5 text-sm"
                  >
                    <div className="flex items-center gap-2">
                      {isInfo ? (
                        <Info className="h-4 w-4 shrink-0 text-indigo-600" />
                      ) : (
                        <AlertTriangle className="h-4 w-4 shrink-0 text-rose-600" />
                      )}
                      <span className="font-semibold text-slate-900">{alert.title}</span>
                    </div>
                    <p className="mt-1 max-w-[72ch] text-xs leading-relaxed text-slate-700">
                      {alert.description}
                    </p>
                    <p className="mt-1.5 text-xs font-medium text-indigo-700">
                      Next step: {alert.suggested_action}
                    </p>
                  </div>
                );
              })}
            </div>
          </div>
        ) : null}
      </section>

      {/* Row 4: Claim Line Items Table */}
      <section className="rounded-xl border border-slate-200 bg-white">
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-4">
          <div>
            <h2 className="text-base font-semibold text-slate-900">Claim line items</h2>
            <p className="mt-0.5 text-xs text-slate-500">
              Select a row to view the claim amount after discount, cost-sharing split, and remark codes.
            </p>
          </div>
          <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-medium text-slate-700 tabular-nums">
            {lineItems.length} {lineItems.length === 1 ? "line" : "lines"}
          </span>
        </div>

        {lineItems.length === 0 ? (
          <div className="px-5 py-8 text-center text-sm text-slate-500">
            No individual claim line items were itemized in this EOB.
          </div>
        ) : (
          <div className="divide-y divide-slate-100">
            <div className="hidden grid-cols-12 gap-3 bg-slate-50/70 px-5 py-2.5 text-xs font-medium text-slate-500 sm:grid">
              <div className="col-span-2">Date</div>
              <div className="col-span-4">Service &amp; CPT</div>
              <div className="col-span-2 text-right">Billed</div>
              <div className="col-span-2 text-right">Plan paid</div>
              <div className="col-span-1 text-right">You owe</div>
              <div className="col-span-1 text-right">Status</div>
            </div>

            {lineItems.map((item) => {
              const isExpanded = expandedIds.has(item.id);
              const badgeStyle = LINE_STATUS_STYLE[item.status] ?? LINE_STATUS_STYLE.COVERED;
              const statusLabel = LINE_STATUS_LABEL[item.status] ?? item.status;

              return (
                <Fragment key={item.id}>
                  <div className="content-auto-row">
                    <button
                      type="button"
                      aria-expanded={isExpanded}
                      onClick={() => toggleRow(item.id)}
                      className="grid w-full grid-cols-1 gap-2 px-5 py-3.5 text-left transition-colors hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-inset focus-visible:outline-indigo-600 sm:grid-cols-12 sm:items-center sm:gap-3"
                    >
                      <div className="flex items-center justify-between sm:col-span-2 sm:justify-start sm:gap-1.5">
                        <span className="inline-flex items-center gap-1.5 text-xs text-slate-600 tabular-nums">
                          {isExpanded ? (
                            <ChevronDown className="h-3.5 w-3.5 text-slate-400" />
                          ) : (
                            <ChevronRight className="h-3.5 w-3.5 text-slate-400" />
                          )}
                          {item.service_date || "—"}
                        </span>
                        <span
                          className={`rounded-full border px-2 py-0.5 text-[11px] font-medium sm:hidden ${badgeStyle}`}
                        >
                          {statusLabel}
                        </span>
                      </div>

                      <div className="sm:col-span-4">
                        <div className="text-sm font-medium text-slate-900">{item.description}</div>
                        {item.cpt_code ? (
                          <div className="text-xs text-slate-500 tabular-nums">
                            CPT {item.cpt_code} · Page {item.page_number}
                          </div>
                        ) : (
                          <div className="text-xs text-slate-500 tabular-nums">
                            Page {item.page_number}
                          </div>
                        )}
                      </div>

                      <div className="flex justify-between text-xs sm:col-span-2 sm:block sm:text-right sm:text-sm">
                        <span className="text-slate-500 sm:hidden">Billed:</span>
                        <span className="font-medium text-slate-700 tabular-nums">
                          {formatCurrency(item.billed_amount)}
                        </span>
                      </div>

                      <div className="flex justify-between text-xs sm:col-span-2 sm:block sm:text-right sm:text-sm">
                        <span className="text-slate-500 sm:hidden">Plan paid:</span>
                        <span className="font-medium text-emerald-700 tabular-nums">
                          {formatCurrency(item.insurance_paid)}
                        </span>
                      </div>

                      <div className="flex justify-between text-xs sm:col-span-1 sm:block sm:text-right sm:text-sm">
                        <span className="text-slate-500 sm:hidden">You owe:</span>
                        <span className="font-semibold text-amber-700 tabular-nums">
                          {formatCurrency(item.patient_responsibility)}
                        </span>
                      </div>

                      <div className="hidden justify-end sm:col-span-1 sm:flex">
                        <span
                          className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${badgeStyle}`}
                        >
                          {statusLabel}
                        </span>
                      </div>
                    </button>

                    {isExpanded ? (
                      <div className="border-t border-slate-100 bg-slate-50/70 px-5 py-3.5 pl-10 text-xs">
                        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                          <div>
                            <div className="text-slate-500">After discount (calculated)</div>
                            <div className="mt-0.5 font-semibold text-slate-900 tabular-nums">
                              {formatCurrency(item.insurance_paid + item.patient_responsibility)}
                            </div>
                          </div>
                          <div>
                            <div className="text-slate-500">Deductible</div>
                            <div className="mt-0.5 font-semibold text-slate-900 tabular-nums">
                              {formatCurrency(item.deductible_amount)}
                            </div>
                          </div>
                          <div>
                            <div className="text-slate-500">Copay</div>
                            <div className="mt-0.5 font-semibold text-slate-900 tabular-nums">
                              {formatCurrency(item.copay_amount)}
                            </div>
                          </div>
                          <div>
                            <div className="text-slate-500">Coinsurance</div>
                            <div className="mt-0.5 font-semibold text-slate-900 tabular-nums">
                              {formatCurrency(item.coinsurance_amount)}
                            </div>
                          </div>
                        </div>

                        {item.remark_code || item.remark_explanation ? (
                          <div className="mt-3 rounded-lg border border-slate-200 bg-white px-3 py-2">
                            <span className="font-semibold text-slate-800">
                              {item.remark_code ? `Remark ${item.remark_code}: ` : "Note: "}
                            </span>
                            <span className="text-slate-700">
                              {item.remark_explanation || "No additional explanation provided."}
                            </span>
                          </div>
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                </Fragment>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
});
