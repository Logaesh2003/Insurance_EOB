import { useCallback, useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { documentsApi } from "../api/client";
import { EOBDashboard } from "../components/EOBDashboard";
import { TopBar } from "../components/TopBar";
import { UploadDropzone } from "../components/UploadDropzone";
import { useAuth } from "../hooks/useAuth";
import type { DocumentSummary } from "../types/api";

export function WorkspacePage() {
  const { user, refreshUser, signOut } = useAuth();
  const queryClient = useQueryClient();
  const hasAutoSelectedRef = useRef(false);
  const [selectedDocId, setSelectedDocId] = useState<string | null>(null);
  const [viewMode, setViewMode] = useState<"upload" | "detail">("upload");

  const docsQuery = useQuery({
    queryKey: ["documents"],
    queryFn: documentsApi.list,
    staleTime: 10_000,
  });

  const documents = docsQuery.data ?? [];

  // Auto-select latest READY or in-progress document once on initial load
  useEffect(() => {
    if (!docsQuery.isSuccess || hasAutoSelectedRef.current) return;
    hasAutoSelectedRef.current = true;
    if (documents.length > 0) {
      const preferred =
        documents.find((d) => d.status === "READY") ??
        documents.find(
          (d) =>
            d.status === "UPLOADED" ||
            d.status === "QUEUED" ||
            d.status === "EXTRACTING" ||
            d.status === "ANALYZING" ||
            d.status === "INDEXING"
        );
      if (preferred) {
        setSelectedDocId(preferred.id);
        setViewMode(preferred.status === "READY" ? "detail" : "upload");
      }
    }
  }, [docsQuery.isSuccess, documents]);

  const activeSummary = documents.find((d) => d.id === selectedDocId) ?? null;
  const shouldFetchDetail =
    viewMode === "detail" && activeSummary !== null && activeSummary.status === "READY";

  const detailQuery = useQuery({
    queryKey: ["document", selectedDocId],
    queryFn: ({ signal }) => documentsApi.get(selectedDocId!, signal),
    enabled: shouldFetchDetail,
    staleTime: 30_000,
  });

  const handleSelectDocument = useCallback((docId: string) => {
    setSelectedDocId(docId);
    const target = documents.find((d) => d.id === docId);
    if (target?.status === "READY") {
      setViewMode("detail");
    } else {
      setViewMode("upload");
    }
  }, [documents]);

  const handleNavigateUpload = useCallback(() => {
    setViewMode("upload");
    setSelectedDocId(null);
  }, []);

  const handleUploadConfirmed = useCallback(
    (doc: DocumentSummary) => {
      setSelectedDocId(doc.id);
      setViewMode(doc.status === "READY" ? "detail" : "upload");
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void refreshUser();
    },
    [queryClient, refreshUser]
  );

  const handleProcessingReady = useCallback(
    (docId: string) => {
      setSelectedDocId(docId);
      setViewMode("detail");
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: ["document", docId] });
      void refreshUser();
    },
    [queryClient, refreshUser]
  );

  const handleProcessingFailed = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ["documents"] });
    void refreshUser();
  }, [queryClient, refreshUser]);

  const handleDeleteDocument = useCallback(
    async (docId: string) => {
      await documentsApi.delete(docId);
      queryClient.removeQueries({ queryKey: ["document", docId] });
      queryClient.removeQueries({ queryKey: ["chat", docId] });
      setSelectedDocId(null);
      setViewMode("upload");
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["documents"] }),
        refreshUser(),
      ]);
    },
    [queryClient, refreshUser]
  );

  if (!user) return null;

  const processingDoc =
    activeSummary &&
    activeSummary.status !== "READY" &&
    activeSummary.status !== "INITIATED"
      ? activeSummary
      : null;

  return (
    <div className="min-h-screen bg-slate-50">
      <TopBar
        user={user}
        documents={documents}
        activeDocumentId={selectedDocId}
        onSelectDocument={handleSelectDocument}
        onNavigateUpload={handleNavigateUpload}
        onSignOut={() => void signOut()}
      />

      {docsQuery.isError ? (
        <div role="alert" className="mx-auto max-w-xl p-8 text-sm text-rose-700">
          Unable to load your documents. <button type="button" className="underline" onClick={() => void docsQuery.refetch()}>Retry</button>
        </div>
      ) : docsQuery.isLoading ? (
        <div className="flex min-h-[60vh] items-center justify-center gap-2 text-sm text-slate-500">
          <Loader2 className="h-4 w-4 animate-spin text-indigo-600" />
          <span>Loading your EOB workspace...</span>
        </div>
      ) : viewMode === "detail" && activeSummary?.status === "READY" ? (
        detailQuery.isError ? (
          <div role="alert" className="mx-auto max-w-xl p-8 text-sm text-rose-700">
            Unable to load EOB analysis. <button type="button" className="underline" onClick={() => void detailQuery.refetch()}>Retry</button>
          </div>
        ) : detailQuery.isLoading || !detailQuery.data ? (
          <div className="flex min-h-[60vh] items-center justify-center gap-2 text-sm text-slate-500">
            <Loader2 className="h-4 w-4 animate-spin text-indigo-600" />
            <span>Loading EOB analysis...</span>
          </div>
        ) : (
          <EOBDashboard
            key={detailQuery.data.id}
            document={detailQuery.data}
            aiRemainingMicros={user.quotas.ai_remaining_micros}
            onDeleteDocument={handleDeleteDocument}
            onBudgetUpdated={refreshUser}
          />
        )
      ) : (
        <main className="px-4 py-10 sm:px-6 sm:py-14">
          <UploadDropzone
            quotas={user.quotas}
            activeProcessingDoc={processingDoc}
            onUploadConfirmed={handleUploadConfirmed}
            onProcessingReady={handleProcessingReady}
            onProcessingFailed={handleProcessingFailed}
            onResetUpload={handleNavigateUpload}
            onDeleteDocument={handleDeleteDocument}
          />
        </main>
      )}
    </div>
  );
}
