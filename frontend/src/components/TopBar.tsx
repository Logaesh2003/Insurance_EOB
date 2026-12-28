import { useEffect, useRef, useState } from "react";
import { ChevronDown, FileText, LogOut, Plus, ShieldCheck, Upload } from "lucide-react";
import { BrandMark } from "./BrandMark";
import { formatDateShort, formatMicrosDollars } from "../lib/format";
import type { DocumentSummary, UserProfile } from "../types/api";

interface TopBarProps {
  user: UserProfile;
  documents: DocumentSummary[];
  activeDocumentId: string | null;
  onSelectDocument: (docId: string) => void;
  onNavigateUpload: () => void;
  onSignOut: () => void;
}

const STATUS_BADGE: Record<string, { label: string; className: string }> = {
  READY: { label: "Ready", className: "bg-emerald-50 text-emerald-700 border-emerald-200" },
  FAILED: { label: "Failed", className: "bg-rose-50 text-rose-700 border-rose-200" },
  EXPIRED: { label: "Expired", className: "bg-slate-100 text-slate-600 border-slate-200" },
  INITIATED: { label: "Pending", className: "bg-amber-50 text-amber-700 border-amber-200" },
};

function getStatusBadge(status: string) {
  return (
    STATUS_BADGE[status] ?? {
      label: "Processing",
      className: "bg-indigo-50 text-indigo-700 border-indigo-200",
    }
  );
}

export function TopBar({
  user,
  documents,
  activeDocumentId,
  onSelectDocument,
  onNavigateUpload,
  onSignOut,
}: TopBarProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  const dropdownRef = useRef<HTMLDivElement>(null);

  const activeDoc = documents.find((d) => d.id === activeDocumentId) ?? null;
  const quotaReached = user.quotas.documents_used >= user.quotas.documents_limit;
  const aiSpent = formatMicrosDollars(user.quotas.ai_spent_micros);
  const aiLimit = formatMicrosDollars(user.quotas.ai_budget_limit_micros);
  const aiRemaining = formatMicrosDollars(user.quotas.ai_remaining_micros);

  useEffect(() => {
    if (!menuOpen) return;
    const handleOutside = (e: MouseEvent) => {
      if (dropdownRef.current && !dropdownRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    };
    const handleEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMenuOpen(false);
    };
    window.addEventListener("mousedown", handleOutside);
    window.addEventListener("keydown", handleEsc);
    return () => {
      window.removeEventListener("mousedown", handleOutside);
      window.removeEventListener("keydown", handleEsc);
    };
  }, [menuOpen]);

  return (
    <header className="sticky top-0 z-30 border-b border-slate-200 bg-white/95 backdrop-blur-sm">
      <div className="mx-auto flex min-h-14 max-w-[1480px] flex-wrap items-center justify-between gap-2 px-4 py-2 sm:px-6 lg:h-14 lg:flex-nowrap lg:py-0">
        <div className="flex min-w-0 items-center gap-3 sm:gap-4">
          <button
            type="button"
            onClick={onNavigateUpload}
            aria-label="Upload an EOB"
            className="flex items-center gap-2.5 rounded-lg py-1 pr-1.5 text-left focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
          >
            <BrandMark className="h-7 w-7 shrink-0" />
            <span className="hidden text-[15px] font-semibold tracking-tight text-slate-900 sm:inline">
              ClarityEOB
            </span>
          </button>

          <div className="h-5 w-px bg-slate-200" aria-hidden="true" />

          <div className="relative min-w-0" ref={dropdownRef}>
            <button
              type="button"
              onClick={() => setMenuOpen((prev) => !prev)}
              aria-expanded={menuOpen}
              aria-controls="eob-document-menu"
              className="flex max-w-[200px] items-center gap-2 rounded-lg border border-slate-200 bg-slate-50/70 px-2.5 py-1.5 text-sm font-medium text-slate-800 transition-colors hover:border-slate-300 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 sm:max-w-[280px]"
            >
              <FileText className="h-4 w-4 shrink-0 text-indigo-600" />
              <span className="truncate">
                {activeDoc
                  ? activeDoc.insurer_name || activeDoc.filename
                  : "Select an EOB"}
              </span>
              <ChevronDown className="h-4 w-4 shrink-0 text-slate-500" />
            </button>

            {menuOpen ? (
              <div
                id="eob-document-menu"
                aria-label="Uploaded EOB documents"
                className="absolute left-0 mt-1.5 w-80 max-w-[calc(100vw-6rem)] rounded-xl border border-slate-200 bg-white p-1.5 shadow-lg"
              >
                <div className="px-2.5 py-1.5 text-xs font-medium text-slate-500">
                  Your EOB Statements ({documents.length})
                </div>

                {documents.length === 0 ? (
                  <div className="px-2.5 py-3 text-xs text-slate-500">
                    No EOB PDFs uploaded yet.
                  </div>
                ) : (
                  <div className="max-h-[min(16rem,40vh)] space-y-1 overflow-y-auto">
                    {documents.map((doc) => {
                      const badge = getStatusBadge(doc.status);
                      const isActive = doc.id === activeDocumentId;
                      return (
                        <button
                          key={doc.id}
                          type="button"
                          onClick={() => {
                            setMenuOpen(false);
                            onSelectDocument(doc.id);
                          }}
                          className={`flex w-full items-start justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-sm transition-colors ${
                            isActive
                              ? "bg-indigo-50/80 text-indigo-950"
                              : "text-slate-700 hover:bg-slate-50"
                          }`}
                        >
                          <div className="min-w-0 flex-1">
                            <div className="truncate font-medium">
                              {doc.insurer_name ? `${doc.insurer_name}` : doc.filename}
                            </div>
                            <div className="truncate text-xs text-slate-500">
                              {doc.insurer_name ? doc.filename : formatDateShort(doc.created_at)}
                            </div>
                          </div>
                          <span
                            className={`shrink-0 rounded-full border px-2 py-0.5 text-[11px] font-medium ${badge.className}`}
                          >
                            {badge.label}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}

                <div className="mt-1.5 border-t border-slate-100 pt-1.5">
                  <button
                    type="button"
                    disabled={quotaReached}
                    title={
                      quotaReached
                        ? `Free-tier limit reached (${user.quotas.documents_used}/${user.quotas.documents_limit} documents used)`
                        : "Upload a new EOB PDF"
                    }
                    onClick={() => {
                      setMenuOpen(false);
                      onNavigateUpload();
                    }}
                    className="flex w-full items-center justify-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-2 text-xs font-semibold text-white transition-colors hover:bg-indigo-700 disabled:cursor-not-allowed disabled:bg-slate-200 disabled:text-slate-500"
                  >
                    {quotaReached ? (
                      <>
                        <Upload className="h-3.5 w-3.5" />
                        <span>Upload limit reached ({user.quotas.documents_used}/{user.quotas.documents_limit})</span>
                      </>
                    ) : (
                      <>
                        <Plus className="h-3.5 w-3.5" />
                        <span>Upload new EOB</span>
                      </>
                    )}
                  </button>
                </div>
              </div>
            ) : null}
          </div>
        </div>

        <div className="flex items-center gap-2 sm:gap-3">
          <div
            className="hidden items-center gap-1.5 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs font-medium text-slate-700 tabular-nums md:flex"
            title={`${user.quotas.documents_used} of ${user.quotas.documents_limit} lifetime free-tier EOB uploads used`}
          >
            <span>
              Docs: {user.quotas.documents_used} / {user.quotas.documents_limit}
            </span>
          </div>

          <div
            className="group relative flex items-center gap-1.5 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs font-medium text-slate-700 tabular-nums"
            tabIndex={0}
            aria-label={`AI Budget: ${aiSpent} spent of ${aiLimit}. Remaining balance ${aiRemaining}.`}
          >
            <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
            <span>
              AI Budget: {aiSpent} / {aiLimit}
            </span>
            <div
              role="tooltip"
              className="pointer-events-none absolute left-0 sm:left-auto sm:right-0 top-full mt-2 hidden w-56 rounded-lg border border-slate-200 bg-slate-900 px-3 py-2 text-xs text-slate-100 shadow-md group-hover:block group-focus:block"
            >
              <div className="font-medium text-white">Remaining balance: {aiRemaining}</div>
              <div className="mt-0.5 text-slate-300">
                Includes Document Intelligence, extraction, and grounded Q&amp;A. Sub-cent usage is shown; pending reservations: {formatMicrosDollars(user.quotas.ai_reserved_micros)}.
              </div>
            </div>
          </div>

          <div className="hidden items-center gap-2 border-l border-slate-200 pl-3 sm:flex">
            <span className="max-w-[120px] truncate text-xs font-medium text-slate-600">
              {user.username}
            </span>
            <button
              type="button"
              onClick={onSignOut}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 transition-colors hover:bg-slate-50 hover:text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
            >
              <LogOut className="h-3.5 w-3.5" />
              <span>Sign out</span>
            </button>
          </div>

          <button
            type="button"
            onClick={onSignOut}
            aria-label="Sign out"
            className="inline-flex items-center justify-center rounded-lg border border-slate-200 p-1.5 text-slate-600 hover:bg-slate-50 sm:hidden"
          >
            <LogOut className="h-4 w-4" />
          </button>
        </div>
      </div>
    </header>
  );
}
