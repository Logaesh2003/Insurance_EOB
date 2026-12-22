import { useCallback, useEffect, useRef, useState } from "react";
import { AlertCircle, CheckCircle2, FileUp, Loader2, ShieldAlert, Trash2 } from "lucide-react";
import { ApiClientError, documentsApi, getAccessToken, refreshSessionToken } from "../api/client";
import { computeFileSha256, formatBytes, generateUuidV4 } from "../lib/format";
import type { DocumentStatus, DocumentSummary, QuotaSummary } from "../types/api";

interface UploadDropzoneProps {
  quotas: QuotaSummary;
  activeProcessingDoc: DocumentSummary | null;
  onUploadConfirmed: (doc: DocumentSummary) => void;
  onProcessingReady: (docId: string) => void;
  onProcessingFailed: () => void;
  onResetUpload: () => void;
  onDeleteDocument: (docId: string) => Promise<void>;
}

const MAX_BYTES = 15 * 1024 * 1024;

const STEP_LABELS = [
  { key: "uploaded", label: "Uploaded" },
  { key: "extracting", label: "Extracting tables" },
  { key: "analyzing", label: "Analyzing benefits" },
  { key: "ready", label: "Ready" },
] as const;

function getStepIndex(status: DocumentStatus | "UPLOADING_CLIENT"): number {
  switch (status) {
    case "UPLOADING_CLIENT":
    case "INITIATED":
    case "UPLOADED":
    case "QUEUED":
      return 0;
    case "EXTRACTING":
      return 1;
    case "ANALYZING":
    case "INDEXING":
      return 2;
    case "READY":
      return 3;
    default:
      return 0;
  }
}

export function UploadDropzone({
  quotas,
  activeProcessingDoc,
  onUploadConfirmed,
  onProcessingReady,
  onProcessingFailed,
  onResetUpload,
  onDeleteDocument,
}: UploadDropzoneProps) {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const uploadInFlightRef = useRef(false);
  const [isDragging, setIsDragging] = useState(false);
  const [isUploading, setIsUploading] = useState(false);
  const [isDeleting, setIsDeleting] = useState(false);
  const [uploadPhaseLabel, setUploadPhaseLabel] = useState<string>("");
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [liveStatus, setLiveStatus] = useState<DocumentStatus | null>(
    activeProcessingDoc?.status ?? null
  );
  const [liveError, setLiveError] = useState<string | null>(
    activeProcessingDoc?.error_message ?? null
  );

  const quotaExhausted = quotas.documents_used >= quotas.documents_limit;
  const remainingSlots = Math.max(0, quotas.documents_limit - quotas.documents_used);

  useEffect(() => {
    setLiveStatus(activeProcessingDoc?.status ?? null);
    setLiveError(activeProcessingDoc?.error_message ?? null);
  }, [activeProcessingDoc?.id, activeProcessingDoc?.status, activeProcessingDoc?.error_message]);

  // Subscribe to SSE live transitions with clean polling fallback
  useEffect(() => {
    const docId = activeProcessingDoc?.id;
    const status = activeProcessingDoc?.status;
    if (!docId || !status || status === "READY" || status === "FAILED" || status === "EXPIRED") {
      return;
    }

    const controller = new AbortController();
    let pollTimer: number | undefined;
    let finished = false;

    const handleStatusUpdate = (nextStatus: DocumentStatus, nextErr: string | null) => {
      if (finished) return;
      setLiveStatus(nextStatus);
      setLiveError(nextErr);
      if (nextStatus === "READY" && !finished) {
        finished = true;
        window.clearTimeout(pollTimer);
        controller.abort();
        onProcessingReady(docId);
      } else if ((nextStatus === "FAILED" || nextStatus === "EXPIRED") && !finished) {
        finished = true;
        window.clearTimeout(pollTimer);
        controller.abort();
        onProcessingFailed();
      }
    };

    const startPollingFallback = () => {
      if (finished || pollTimer !== undefined) return;
      pollTimer = window.setTimeout(async () => {
        pollTimer = undefined;
        if (finished) return;
        try {
          const doc = await documentsApi.get(docId, controller.signal);
          handleStatusUpdate(doc.status, doc.error_message);
        } catch {
          // Keep polling quietly on transient errors
        } finally {
          startPollingFallback();
        }
      }, 2500);
    };

    (async () => {
      try {
        let token = getAccessToken();
        if (!token) {
          const refreshed = await refreshSessionToken();
          token = refreshed?.access_token ?? null;
        }
        const res = await fetch(documentsApi.eventsUrl(docId), {
          headers: token ? { Authorization: `Bearer ${token}` } : {},
          credentials: "include",
          signal: controller.signal,
        });

        if (!res.ok || !res.body) {
          startPollingFallback();
          return;
        }

        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";

        while (!finished) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });

          const events = buffer.split(/\r?\n\r?\n/);
          buffer = events.pop() ?? "";

          for (const rawEvent of events) {
            const lines = rawEvent.split(/\r?\n/);
            let eventName = "message";
            let dataLine = "";
            for (const line of lines) {
              if (line.startsWith("event:")) eventName = line.slice(6).trim();
              if (line.startsWith("data:")) dataLine += line.slice(5).trim();
            }
            if (eventName === "status" && dataLine) {
              const parsed = JSON.parse(dataLine) as {
                status: DocumentStatus;
                error_message: string | null;
              };
              handleStatusUpdate(parsed.status, parsed.error_message);
            }
          }
        }
        // If stream closed before a terminal status, fall back to polling
        if (!finished && !controller.signal.aborted) {
          startPollingFallback();
        }
      } catch (err) {
        if (!controller.signal.aborted && !finished) {
          startPollingFallback();
        } else if (err instanceof Error && err.name !== "AbortError") {
          startPollingFallback();
        }
      }
    })();

    return () => {
      finished = true;
      controller.abort();
      if (pollTimer !== undefined) {
        window.clearTimeout(pollTimer);
      }
    };
  }, [activeProcessingDoc?.id, activeProcessingDoc?.status, onProcessingFailed, onProcessingReady]);

  const handleFile = useCallback(
    async (file: File) => {
      if (uploadInFlightRef.current || quotaExhausted) return;
      setErrorMessage(null);
      if (!file.name.toLowerCase().endsWith(".pdf")) {
        setErrorMessage("Only PDF files (.pdf) are accepted.");
        return;
      }
      if (file.size === 0 || file.size > MAX_BYTES) {
        setErrorMessage("PDF must be between 1 byte and 15 MB.");
        return;
      }

      uploadInFlightRef.current = true;
      setIsUploading(true);
      try {
        const headerBytes = new Uint8Array(await file.slice(0, 16).arrayBuffer());
        const headerStr = new TextDecoder().decode(headerBytes).trimStart();
        if (!headerStr.startsWith("%PDF-")) {
          setErrorMessage("This file does not appear to be a valid PDF document.");
          return;
        }
        setUploadPhaseLabel("Hashing PDF locally...");
        const sha256 = await computeFileSha256(file);
        const idempotencyKey = generateUuidV4();

        setUploadPhaseLabel("Reserving secure upload link...");
        const initRes = await documentsApi.initiate(
          {
            filename: file.name,
            file_size_bytes: file.size,
            sha256_hash: sha256,
          },
          idempotencyKey
        );

        if (initRes.deduplicated && !initRes.upload_url) {
          // Already uploaded/processed earlier: open or continue immediately
          onUploadConfirmed(initRes.document);
          if (initRes.document.status === "READY") {
            onProcessingReady(initRes.document.id);
          }
          return;
        }

        if (initRes.upload_url) {
          setUploadPhaseLabel("Uploading PDF to encrypted Azure storage...");
          await documentsApi.uploadToSasUrl(initRes.upload_url, initRes.upload_headers, file);
        }

        setUploadPhaseLabel("Verifying PDF and queueing analysis...");
        const confirmRes = await documentsApi.confirm(initRes.document.id);
        onUploadConfirmed(confirmRes.document);
      } catch (err) {
        if (err instanceof ApiClientError) {
          setErrorMessage(err.message);
        } else {
          setErrorMessage("Upload failed before completion. Please try again.");
        }
        onProcessingFailed();
      } finally {
        uploadInFlightRef.current = false;
        setIsUploading(false);
        setUploadPhaseLabel("");
      }
    },
    [onProcessingReady, onUploadConfirmed, onProcessingFailed, quotaExhausted]
  );

  // Render calm 4-step progress stepper while active document is processing
  if (
    isUploading ||
    (activeProcessingDoc &&
      liveStatus &&
      liveStatus !== "READY" &&
      liveStatus !== "INITIATED")
  ) {
    const isFailed = liveStatus === "FAILED" || liveStatus === "EXPIRED";
    const activeIdx = isUploading ? 0 : getStepIndex(liveStatus ?? "QUEUED");

    return (
      <section className="mx-auto max-w-2xl rounded-2xl border border-slate-200 bg-white p-6 sm:p-8">
        <div className="flex items-start justify-between gap-4">
          <div>
            <h2 className="text-lg font-semibold text-slate-900">
              {isFailed ? "Unable to process this EOB" : "Analyzing your EOB statement"}
            </h2>
            <p className="mt-1 text-sm text-slate-600">
              {isUploading
                ? uploadPhaseLabel
                : activeProcessingDoc?.filename}
              {activeProcessingDoc?.file_size_bytes
                ? ` (${formatBytes(activeProcessingDoc.file_size_bytes)})`
                : ""}
            </p>
            {!isUploading && !isFailed && liveStatus ? (
              <p className="mt-1 text-xs font-medium text-indigo-700">
                Stage: {liveStatus.charAt(0) + liveStatus.slice(1).toLowerCase()}
              </p>
            ) : null}
          </div>
          {!isFailed ? (
            <Loader2 className="h-5 w-5 shrink-0 animate-spin text-indigo-600" />
          ) : (
            <ShieldAlert className="h-5 w-5 shrink-0 text-rose-600" />
          )}
        </div>

        {isFailed ? (
          <div className="mt-5 space-y-4">
            <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
              <p className="font-medium">Processing stopped</p>
              <p className="mt-1">
                {liveError || "Please check that the PDF is readable and under 40 pages."}
              </p>
            </div>
            <div className="flex flex-wrap items-center justify-end gap-2">
              {activeProcessingDoc ? (
                <button
                  type="button"
                  disabled={isDeleting}
                  onClick={async () => {
                    setIsDeleting(true);
                    try {
                      await onDeleteDocument(activeProcessingDoc.id);
                    } finally {
                      setIsDeleting(false);
                    }
                  }}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 transition-colors hover:border-rose-200 hover:bg-rose-50 hover:text-rose-700 disabled:opacity-50"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  <span>{isDeleting ? "Deleting..." : "Delete record"}</span>
                </button>
              ) : null}
              <button
                type="button"
                onClick={onResetUpload}
                className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white transition-colors hover:bg-indigo-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
              >
                <FileUp className="h-3.5 w-3.5" />
                <span>Upload new EOB</span>
              </button>
            </div>
          </div>
        ) : (
          <ol className="mt-7 grid grid-cols-4 gap-2 sm:gap-4" aria-label="Processing progress">
            {STEP_LABELS.map((step, idx) => {
              const completed = idx < activeIdx;
              const current = idx === activeIdx;
              return (
                <li key={step.key} className="flex flex-col gap-2">
                  <div className="flex items-center gap-2">
                    <span
                      className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-xs font-semibold tabular-nums ${
                        completed
                          ? "bg-emerald-600 text-white"
                          : current
                          ? "bg-indigo-600 text-white"
                          : "bg-slate-100 text-slate-500"
                      }`}
                    >
                      {completed ? <CheckCircle2 className="h-4 w-4" /> : idx + 1}
                    </span>
                    <div
                      className={`h-1 flex-1 rounded-full ${
                        completed
                          ? "bg-emerald-500"
                          : current
                          ? "bg-indigo-200"
                          : "bg-slate-100"
                      }`}
                    />
                  </div>
                  <span
                    className={`text-xs font-medium ${
                      current ? "text-indigo-700" : completed ? "text-emerald-700" : "text-slate-500"
                    }`}
                  >
                    {step.label}
                  </span>
                </li>
              );
            })}
          </ol>
        )}
      </section>
    );
  }

  return (
    <section className="mx-auto max-w-2xl rounded-2xl border border-slate-200 bg-white p-6 sm:p-8">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-slate-900">
            Upload an Explanation of Benefits
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Get clear financial breakdowns, savings insights, and source-cited answers.
          </p>
        </div>
        <span className="rounded-full border border-slate-200 bg-slate-50 px-3 py-1 text-xs font-medium text-slate-700 tabular-nums">
          {remainingSlots} of {quotas.documents_limit} slots left
        </span>
      </div>

      <div
        onDragOver={(e) => {
          e.preventDefault();
          if (!quotaExhausted) setIsDragging(true);
        }}
        onDragLeave={() => setIsDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setIsDragging(false);
          if (quotaExhausted) return;
          const file = e.dataTransfer.files[0];
          if (file) void handleFile(file);
        }}
        className={`mt-6 rounded-xl border-2 border-dashed p-8 text-center transition-colors ${
          quotaExhausted
            ? "border-slate-200 bg-slate-50 opacity-75"
            : isDragging
            ? "border-indigo-500 bg-indigo-50/60"
            : "border-slate-300 bg-slate-50/50 hover:border-indigo-400 hover:bg-slate-50"
        }`}
      >
        <input
          ref={fileInputRef}
          type="file"
          accept="application/pdf,.pdf"
          disabled={quotaExhausted}
          className="hidden"
          onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) void handleFile(file);
            e.target.value = "";
          }}
        />

        <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-xl bg-indigo-50 text-indigo-600">
          <FileUp className="h-6 w-6" />
        </div>

        <p className="mt-4 text-sm font-medium text-slate-900">
          {quotaExhausted
            ? `You have used all ${quotas.documents_limit} free-tier document uploads`
            : "Drop your EOB PDF here, or browse from your device"}
        </p>
        <p className="mt-1 text-xs text-slate-500">
          PDF up to 15 MB and 40 pages. Duplicate files are detected automatically without using a slot.
        </p>

        <button
          type="button"
          disabled={quotaExhausted}
          onClick={() => fileInputRef.current?.click()}
          className="mt-5 inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white transition-colors hover:bg-indigo-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed disabled:bg-slate-300 disabled:text-slate-600"
        >
          <span>Choose PDF file</span>
        </button>
      </div>

      {errorMessage ? (
        <div
          role="alert"
          className="mt-4 flex items-start gap-2.5 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
          <span>{errorMessage}</span>
        </div>
      ) : null}
    </section>
  );
}
