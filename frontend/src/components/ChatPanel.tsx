import { memo, useCallback, useEffect, useId, useMemo, useRef, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertCircle, BookOpen, Loader2, Send, Sparkles, X } from "lucide-react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  buildApiErrorFromResponse,
  chatApi,
  documentsApi,
  getAccessToken,
  refreshSessionToken,
} from "../api/client";
import { formatMicrosDollars } from "../lib/format";
import { SourceExcerpt } from "./SourceExcerpt";
import type { ChatCitation, ChatMessage } from "../types/api";

interface ChatPanelProps {
  documentId: string;
  aiRemainingMicros: number;
  onBudgetUpdated: () => void;
  onCloseMobile?: () => void;
}

const STARTER_CHIPS = [
  "Why do I owe this amount?",
  "How much did my in-network discount save me?",
  "Are any charges denied or flagged?",
  "Explain my procedures in plain English",
];

function formatTextWithPageTokens(text: string): string {
  return text.replace(/\[Page\s+(\d+)\]/gi, "[Page $1](#cite-page-$1)");
}

const AssistantMarkdownContent = memo(function AssistantMarkdownContent({
  content,
  onOpenCitation,
}: {
  content: string;
  onOpenCitation: (pageNumber: number) => void;
}) {
  const formatted = useMemo(() => formatTextWithPageTokens(content), [content]);

  const components = useMemo<Components>(
    () => ({
      a: ({ href, children }) => {
        if (href && href.startsWith("#cite-page-")) {
          const pageNum = Number(href.replace("#cite-page-", ""));
          return (
            <button
              type="button"
              onClick={() => onOpenCitation(pageNum)}
              className="mx-0.5 inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50 px-1.5 py-0.5 text-[11px] font-semibold text-indigo-700 no-underline transition-colors hover:bg-indigo-100"
            >
              {children}
            </button>
          );
        }
        return (
          <a href={href} target="_blank" rel="noreferrer" className="text-indigo-600 underline">
            {children}
          </a>
        );
      },
    }),
    [onOpenCitation]
  );

  return (
    <div className="prose prose-sm prose-slate max-w-none leading-relaxed [&_p]:my-1.5 [&_ul]:my-1.5 [&_li]:my-0.5">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
        {formatted}
      </ReactMarkdown>
    </div>
  );
});

export function ChatPanel({
  documentId,
  aiRemainingMicros,
  onBudgetUpdated,
  onCloseMobile,
}: ChatPanelProps) {
  const queryClient = useQueryClient();
  const [input, setInput] = useState("");
  const [isStreaming, setIsStreaming] = useState(false);
  const [streamingText, setStreamingText] = useState("");
  const [pendingUserQuestion, setPendingUserQuestion] = useState<string | null>(null);
  const [streamError, setStreamError] = useState<string | null>(null);
  const [budgetExhausted, setBudgetExhausted] = useState(aiRemainingMicros <= 0);
  const [activeCitationPage, setActiveCitationPage] = useState<number | null>(null);
  const [lastCostMicros, setLastCostMicros] = useState<number | null>(null);
  const inputId = useId();
  const endRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const followOutputRef = useRef(true);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    setBudgetExhausted(aiRemainingMicros <= 0);
  }, [aiRemainingMicros]);

  useEffect(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setIsStreaming(false);
    setStreamingText("");
    setPendingUserQuestion(null);
    setStreamError(null);
    setActiveCitationPage(null);
    setInput("");
    setLastCostMicros(null);
    followOutputRef.current = true;
    return () => abortRef.current?.abort();
  }, [documentId]);

  const historyQuery = useQuery({
    queryKey: ["chat", documentId],
    queryFn: ({ signal }) => chatApi.history(documentId, signal),
    staleTime: 30_000,
  });

  const messages: ChatMessage[] = historyQuery.data?.messages ?? [];

  useEffect(() => {
    if (followOutputRef.current && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [messages.length, streamingText, pendingUserQuestion]);

  const citationQuery = useQuery({
    queryKey: ["citations", documentId, activeCitationPage],
    queryFn: ({ signal }) => documentsApi.chunksByPage(documentId, activeCitationPage!, signal),
    enabled: activeCitationPage !== null,
    staleTime: 60_000,
  });
  const citationSnippets = citationQuery.data ?? [];
  const loadingCitation = citationQuery.isLoading;

  const handleOpenCitation = useCallback(
    (pageNumber: number) => {
      setActiveCitationPage(pageNumber);
    },
    []
  );

  const sendQuestion = useCallback(
    async (rawQuestion: string) => {
      const trimmed = rawQuestion.trim();
      if (!trimmed || trimmed.length > 2000 || abortRef.current || budgetExhausted) return;
      followOutputRef.current = true;

      setStreamError(null);
      setPendingUserQuestion(trimmed);
      setStreamingText("");
      setIsStreaming(true);
      setInput("");

      const controller = new AbortController();
      abortRef.current = controller;
      const isCurrent = () => abortRef.current === controller && !controller.signal.aborted;

      try {
        let token = getAccessToken();
        if (!token) {
          const refreshed = await refreshSessionToken();
          token = refreshed?.access_token ?? null;
        }

        let res = await fetch(chatApi.streamUrl(documentId), {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...(token ? { Authorization: `Bearer ${token}` } : {}),
          },
          credentials: "include",
          body: JSON.stringify({ question: trimmed }),
          signal: controller.signal,
        });

        if (res.status === 401) {
          const refreshed = await refreshSessionToken();
          if (refreshed?.access_token) {
            res = await fetch(chatApi.streamUrl(documentId), {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
                Authorization: `Bearer ${refreshed.access_token}`,
              },
              credentials: "include",
              body: JSON.stringify({ question: trimmed }),
              signal: controller.signal,
            });
          }
        }

        if (!isCurrent()) return;
        if (!res.ok) {
          const err = await buildApiErrorFromResponse(res);
          if (!isCurrent()) return;
          if (err.error_code === "AI_BUDGET_EXCEEDED" || res.status === 402) {
            setBudgetExhausted(true);
          }
          setStreamError(err.message);
          setPendingUserQuestion(null);
          return;
        }

        if (!res.body) {
          throw new Error("Empty response stream");
        }

        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        let sawStreamError = false;
        let sawDone = false;

        while (!sawDone && !sawStreamError) {
          const { value, done } = await reader.read();
          if (!isCurrent()) return;
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const frames = buffer.split(/\r?\n\r?\n/);
          buffer = frames.pop() ?? "";

          for (const frame of frames) {
            const lines = frame.split(/\r?\n/);
            let eventType = "message";
            let dataRaw = "";
            for (const line of lines) {
              if (line.startsWith("event:")) eventType = line.slice(6).trim();
              if (line.startsWith("data:")) dataRaw += line.slice(5).trim();
            }
            if (!dataRaw) continue;

            if (eventType === "token") {
              const parsed = JSON.parse(dataRaw) as { delta: string };
              setStreamingText((prev) => prev + parsed.delta);
            } else if (eventType === "error") {
              sawStreamError = true;
              const parsed = JSON.parse(dataRaw) as { message?: string };
              setStreamError(parsed.message ?? "Unable to stream answer.");
            } else if (eventType === "done") {
              const parsed = JSON.parse(dataRaw) as { actual_cost_micros: number };
              sawDone = true;
              setLastCostMicros(parsed.actual_cost_micros);
            }
          }
        }

        await reader.cancel();
        if (!sawDone && !sawStreamError) {
          throw new Error("Stream ended before completion");
        }
        if (sawDone) {
          await queryClient.invalidateQueries({ queryKey: ["chat", documentId] });
        }
        if (!isCurrent()) return;
        setPendingUserQuestion(null);
        setStreamingText("");
      } catch (err) {
        if (isCurrent() && !(err instanceof Error && err.name === "AbortError")) {
          setStreamError("Connection interrupted while streaming answer. Please try again.");
          setPendingUserQuestion(null);
        }
      } finally {
        onBudgetUpdated();
        if (abortRef.current === controller) {
          setIsStreaming(false);
          abortRef.current = null;
        }
      }
    },
    [budgetExhausted, documentId, onBudgetUpdated, queryClient]
  );

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    void sendQuestion(input);
  };

  return (
    <aside className="flex h-full min-h-0 min-w-0 flex-col bg-white">
      <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3.5">
        <div className="flex items-center gap-2">
          <Sparkles className="h-4 w-4 text-indigo-600" />
          <h2 className="text-sm font-semibold text-slate-900">Ask about this EOB</h2>
        </div>
        <div className="flex items-center gap-2">
          <span className="rounded-full border border-slate-200 bg-slate-50 px-2.5 py-0.5 text-[11px] font-medium text-slate-600 tabular-nums">
            {formatMicrosDollars(aiRemainingMicros)} left
          </span>
          {onCloseMobile ? (
            <button
              type="button"
              onClick={onCloseMobile}
              aria-label="Close chat panel"
              className="rounded-lg p-1 text-slate-500 hover:bg-slate-100 lg:hidden"
            >
              <X className="h-4 w-4" />
            </button>
          ) : null}
        </div>
      </div>

      {activeCitationPage !== null ? (
        <div className="border-b border-indigo-200 bg-indigo-50/60 px-4 py-3">
          <div className="flex items-center justify-between">
            <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-indigo-900">
              <BookOpen className="h-3.5 w-3.5 text-indigo-600" />
              Source excerpt · Page {activeCitationPage}
            </span>
            <button
              type="button"
              onClick={() => setActiveCitationPage(null)}
              aria-label="Close citation preview"
              className="rounded p-0.5 text-indigo-700 hover:bg-indigo-100"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
          {citationQuery.isError ? (
            <p role="alert" className="mt-2 text-xs text-rose-700">Unable to load the source excerpt. <button type="button" onClick={() => void citationQuery.refetch()} className="underline">Retry</button></p>
          ) : loadingCitation ? (
            <div className="mt-2 flex items-center gap-1.5 text-xs text-indigo-700">
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              Loading source passage...
            </div>
          ) : citationSnippets.length === 0 ? (
            <p className="mt-1.5 text-xs text-slate-600">
              No text snippets found for page {activeCitationPage}.
            </p>
          ) : (
            <div className="mt-2 max-h-64 space-y-2 overflow-y-auto pr-1 text-xs text-slate-700">
              {citationSnippets.map((snip, idx) => (
                <div key={idx} className="rounded-lg border border-indigo-100 bg-white p-2.5">
                  {snip.section_title ? (
                    <div className="mb-1 font-semibold text-slate-900">{snip.section_title}</div>
                  ) : null}
                  <SourceExcerpt content={snip.content} />
                </div>
              ))}
            </div>
          )}
        </div>
      ) : null}

      <div ref={scrollRef} onScroll={() => {
        const el = scrollRef.current;
        if (el) followOutputRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 64;
      }} className="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain break-words px-4 py-4">
        {historyQuery.isError ? (
          <div role="alert" className="text-sm text-rose-700">
            Unable to load conversation. <button type="button" onClick={() => void historyQuery.refetch()} className="underline">Retry</button>
          </div>
        ) : null}
        {historyQuery.isLoading ? (
          <div className="flex items-center gap-2 text-xs text-slate-500">
            <Loader2 className="h-4 w-4 animate-spin" />
            Loading conversation...
          </div>
        ) : null}

        {messages.length === 0 && !pendingUserQuestion ? (
          <div className="space-y-3 pt-2">
            <p className="text-xs leading-relaxed text-slate-600">
              Answers are strictly grounded in your uploaded EOB and include clickable page citations.
            </p>
            <div className="flex flex-col gap-2">
              {STARTER_CHIPS.map((chip) => (
                <button
                  key={chip}
                  type="button"
                  disabled={budgetExhausted || isStreaming}
                  onClick={() => void sendQuestion(chip)}
                  className="rounded-xl border border-slate-200 bg-slate-50/70 px-3 py-2 text-left text-xs font-medium text-slate-700 transition-colors hover:border-indigo-300 hover:bg-indigo-50/60 hover:text-indigo-900 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {chip}
                </button>
              ))}
            </div>
          </div>
        ) : null}

        {messages.map((msg) => (
          <div
            key={msg.id}
            className={`content-auto-msg flex flex-col ${
              msg.role === "user" ? "items-end" : "items-start"
            }`}
          >
            <div
              className={`max-w-[92%] rounded-2xl px-3.5 py-2.5 text-sm ${
                msg.role === "user"
                  ? "bg-indigo-600 text-white"
                  : "border border-slate-200 bg-slate-50 text-slate-800"
              }`}
            >
              {msg.role === "user" ? (
                <p className="whitespace-pre-wrap">{msg.content}</p>
              ) : (
                <AssistantMarkdownContent
                  content={msg.content}
                  onOpenCitation={handleOpenCitation}
                />
              )}
            </div>

            {msg.role === "assistant" && msg.citations.length > 0 ? (
              <div className="mt-1.5 flex flex-wrap gap-1.5">
                {msg.citations.map((cit: ChatCitation, idx: number) => (
                  <button
                    key={`${msg.id}-cit-${idx}`}
                    type="button"
                    onClick={() => handleOpenCitation(cit.page_number)}
                    className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-600 hover:border-indigo-300 hover:text-indigo-700"
                  >
                    <span>Page {cit.page_number}</span>
                  </button>
                ))}
              </div>
            ) : null}
          </div>
        ))}

        {pendingUserQuestion ? (
          <div className="flex flex-col items-end">
            <div className="max-w-[92%] rounded-2xl bg-indigo-600 px-3.5 py-2.5 text-sm text-white">
              <p className="whitespace-pre-wrap">{pendingUserQuestion}</p>
            </div>
          </div>
        ) : null}

        {isStreaming ? (
          <div className="flex flex-col items-start">
            <div className="max-w-[92%] rounded-2xl border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-sm text-slate-800">
              {streamingText ? (
                <AssistantMarkdownContent
                  content={streamingText}
                  onOpenCitation={handleOpenCitation}
                />
              ) : (
                <span className="inline-flex items-center gap-1.5 text-xs text-slate-500">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  Checking your EOB...
                </span>
              )}
            </div>
          </div>
        ) : null}

        {streamError ? (
          <div
            role="alert"
            className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2.5 text-xs text-rose-800"
          >
            <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-600" />
            <span>{streamError}</span>
          </div>
        ) : null}

        <div ref={endRef} />
      </div>

      <div className="border-t border-slate-200 p-3.5">
        {budgetExhausted ? (
          <div className="rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-900">
            <p className="font-semibold">Insufficient AI budget for another answer</p>
            <p className="mt-0.5 text-amber-800">
              Your structured EOB metrics and line items remain available, while new AI chat questions are paused.
            </p>
          </div>
        ) : (
          <form onSubmit={handleSubmit} className="flex items-end gap-2">
            <label htmlFor={inputId} className="sr-only">
              Ask a question about this EOB
            </label>
            <textarea
              id={inputId}
              maxLength={2000}
              rows={2}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  void sendQuestion(input);
                }
              }}
              placeholder="Ask about charges, codes, or coverage..."
              disabled={isStreaming}
              className="flex-1 resize-none rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-indigo-500 focus:bg-white focus:outline-none disabled:opacity-60"
            />
            <button
              type="submit"
              disabled={isStreaming || !input.trim()}
              aria-label="Send question"
              className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-indigo-600 text-white transition-colors hover:bg-indigo-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed disabled:bg-slate-200 disabled:text-slate-400"
            >
              {isStreaming ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Send className="h-4 w-4" />
              )}
            </button>
          </form>
        )}

        {lastCostMicros !== null ? (
          <p role="status" className="mt-2 text-xs text-slate-600 tabular-nums">
            Last answer: {formatMicrosDollars(lastCostMicros)} · Budget includes retrieval usage.
          </p>
        ) : null}
        <p className="mt-2 text-[11px] leading-snug text-slate-500">
          Informational summary only—not medical, legal, or billing advice. Always compare against your provider&apos;s bill.
        </p>
      </div>
    </aside>
  );
}
