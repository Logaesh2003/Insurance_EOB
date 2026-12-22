"""Structure-aware markdown chunking, hybrid pgvector+tsvector RRF retrieval, and grounded SSE chat."""

import logging
import re
import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass

import orjson
import tiktoken
from anyio import CancelScope
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncAzureOpenAI,
    RateLimitError,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_random_exponential,
)

from app.core.config import get_settings
from app.core.exceptions import ServiceConfigurationError
from app.core.pricing import calculate_llm_cost_micros, estimate_llm_cost_micros
from app.db.models import ChatMessage, ChatSession, Document, DocumentChunk
from app.schemas.chat import ChatCitation
from app.services.budget_service import BudgetService, ReservationResult
from app.services.doc_intel_service import split_markdown_pages

logger = logging.getLogger(__name__)

# Static prompt-caching friendly system prefix (kept constant across turns/users)
RAG_CHAT_STATIC_SYSTEM_PREFIX = """You are ClarityEOB Assistant, a calm, accurate healthcare insurance EOB specialist.
Your ONLY knowledge source is the verified EOB financial summary and the retrieved EOB document excerpts provided below.

Strict Grounding Rules:
1. Answer clearly in plain English without unnecessary jargon.
2. Cite exact supporting pages inline as [Page X] (for example: "Your plan applied $350.00 toward your deductible [Page 1].").
3. Never fabricate CPT codes, dollar amounts, remark explanations, or coverage rules that are not explicitly present in the provided EOB context.
4. If the EOB does not contain enough information to answer a question, state clearly what is missing from the document.
5. Keep calculations consistent with the verified EOB metrics JSON.
6. End substantive answers with a brief reminder that this explanation is informational only and not medical, legal, or billing advice."""

_CITATION_PAGE_RE = re.compile(r"\[Page\s+(\d+)\]", re.IGNORECASE)
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$")


def _get_encoding() -> tiktoken.Encoding:
    try:
        return tiktoken.get_encoding("o200k_base")
    except Exception:
        return tiktoken.get_encoding("cl100k_base")


def _count_tokens(text_val: str, enc: tiktoken.Encoding) -> int:
    return len(enc.encode(text_val))


@dataclass(frozen=True, slots=True)
class MarkdownChunk:
    chunk_index: int
    page_number: int
    section_title: str | None
    content: str
    token_count: int


@dataclass(slots=True)
class PreparedChatContext:
    user_id: uuid.UUID
    document_id: uuid.UUID
    question: str
    deployment: str
    messages: list[dict[str, str]]
    retrieved_chunks: list[DocumentChunk]
    reservation: ReservationResult
    est_input_tokens: int
    max_output_tokens: int


def _split_into_atomic_blocks(page_markdown: str) -> list[tuple[str | None, str, bool]]:
    """Split a page into (section_title, block_text, is_table) preserving markdown & HTML tables."""
    lines = page_markdown.splitlines()
    blocks: list[tuple[str | None, str, bool]] = []
    current_section: str | None = None
    buf: list[str] = []
    in_html_table = False
    in_md_table = False

    def flush(is_tbl: bool) -> None:
        nonlocal buf
        joined = "\n".join(buf).strip()
        if joined:
            blocks.append((current_section, joined, is_tbl))
        buf = []

    for line in lines:
        stripped = line.strip()

        if "<table" in stripped.lower():
            flush(False)
            in_html_table = True
            buf.append(line)
            if "</table>" in stripped.lower():
                flush(True)
                in_html_table = False
            continue

        if in_html_table:
            buf.append(line)
            if "</table>" in stripped.lower():
                flush(True)
                in_html_table = False
            continue

        heading_match = _HEADING_RE.match(stripped)
        if heading_match and not in_md_table:
            flush(False)
            current_section = heading_match.group(2).strip()[:255]
            buf.append(line)
            continue

        is_pipe_line = stripped.startswith("|") and stripped.endswith("|")
        if is_pipe_line:
            if not in_md_table:
                flush(False)
                in_md_table = True
            buf.append(line)
            continue
        if in_md_table:
            flush(True)
            in_md_table = False

        if not stripped:
            flush(False)
        else:
            buf.append(line)

    flush(in_html_table or in_md_table)
    return blocks


def chunk_eob_markdown(
    markdown: str,
    min_tokens: int = 500,
    max_tokens: int = 700,
    overlap_tokens: int = 100,
) -> list[MarkdownChunk]:
    """Structure-aware chunker targeting 500-700 tokens, keeping tables intact with page & section metadata."""
    enc = _get_encoding()
    pages = split_markdown_pages(markdown)
    if not pages:
        return []

    chunks: list[MarkdownChunk] = []
    chunk_idx = 0

    for page_num, page_md in pages:
        blocks = _split_into_atomic_blocks(page_md)
        if not blocks:
            continue

        current_parts: list[str] = []
        current_tokens = 0
        current_section: str | None = blocks[0][0]

        def emit_chunk(parts: list[str], p_num: int, sec: str | None) -> None:
            nonlocal chunk_idx
            text_out = "\n\n".join(parts).strip()
            if not text_out:
                return
            toks = _count_tokens(text_out, enc)
            chunks.append(
                MarkdownChunk(
                    chunk_index=chunk_idx,
                    page_number=p_num,
                    section_title=sec,
                    content=text_out,
                    token_count=toks,
                )
            )
            chunk_idx += 1

        for sec_title, block_text, is_table in blocks:
            block_tokens = _count_tokens(block_text, enc)

            if block_tokens > max_tokens and not is_table:
                if current_parts:
                    emit_chunk(current_parts, page_num, current_section)
                    current_parts = []
                    current_tokens = 0
                token_ids = enc.encode(block_text)
                step = max(1, max_tokens - overlap_tokens)
                for start in range(0, len(token_ids), step):
                    sub_ids = token_ids[start : start + max_tokens]
                    sub_text = enc.decode(sub_ids).strip()
                    if sub_text:
                        chunks.append(
                            MarkdownChunk(
                                chunk_index=chunk_idx,
                                page_number=page_num,
                                section_title=sec_title or current_section,
                                content=sub_text,
                                token_count=len(sub_ids),
                            )
                        )
                        chunk_idx += 1
                current_section = sec_title or current_section
                continue

            if current_parts and (current_tokens + block_tokens > max_tokens):
                prev_text = "\n\n".join(current_parts)
                emit_chunk(current_parts, page_num, current_section)
                overlap_prefix = ""
                if not is_table and overlap_tokens > 0:
                    prev_ids = enc.encode(prev_text)
                    tail_ids = prev_ids[-overlap_tokens:]
                    overlap_prefix = enc.decode(tail_ids).strip()
                current_parts = [overlap_prefix] if overlap_prefix else []
                current_tokens = _count_tokens(overlap_prefix, enc) if overlap_prefix else 0
                current_section = sec_title or current_section

            if sec_title:
                current_section = sec_title

            current_parts.append(block_text)
            current_tokens += block_tokens

            if is_table and current_tokens >= min_tokens:
                emit_chunk(current_parts, page_num, current_section)
                current_parts = []
                current_tokens = 0

        if current_parts:
            emit_chunk(current_parts, page_num, current_section)

    return chunks


def compute_rrf_ranking(
    vector_ranked_ids: list[uuid.UUID],
    fts_ranked_ids: list[uuid.UUID],
    *,
    k: int = 60,
    top_n: int = 6,
) -> list[uuid.UUID]:
    """Combine dense vector and full-text rank lists using Reciprocal Rank Fusion (RRF)."""
    scores: dict[uuid.UUID, float] = {}
    for rank, cid in enumerate(vector_ranked_ids, start=1):
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank)
    for rank, cid in enumerate(fts_ranked_ids, start=1):
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank)
    ordered = sorted(scores.items(), key=lambda pair: pair[1], reverse=True)
    return [cid for cid, _ in ordered[:top_n]]


def extract_citations_from_answer(
    answer_text: str,
    retrieved_chunks: list[DocumentChunk],
) -> list[ChatCitation]:
    """Match [Page X] citations emitted in the assistant answer to retrieved chunk metadata."""
    cited_pages: list[int] = []
    seen_pages: set[int] = set()
    for match in _CITATION_PAGE_RE.finditer(answer_text):
        page_num = int(match.group(1))
        if page_num not in seen_pages:
            seen_pages.add(page_num)
            cited_pages.append(page_num)

    by_page: dict[int, DocumentChunk] = {}
    for chunk in retrieved_chunks:
        by_page.setdefault(chunk.page_number, chunk)

    citations: list[ChatCitation] = []
    for page_num in cited_pages:
        chunk = by_page.get(page_num)
        if chunk is not None:
            snippet = chunk.content.strip().replace("\n", " ")[:220]
            citations.append(
                ChatCitation(
                    page_number=page_num,
                    section_title=chunk.section_title,
                    snippet=snippet,
                )
            )
    return citations


def _is_transient_openai_error(exc: BaseException) -> bool:
    if isinstance(exc, (APIConnectionError, APITimeoutError, RateLimitError)):
        return True
    if isinstance(exc, APIStatusError):
        return exc.status_code in (408, 429, 500, 502, 503, 504)
    return False


class RAGService:
    """Handles embeddings, hybrid pgvector+tsvector retrieval, and grounded SSE chat."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        budget_service: BudgetService,
    ) -> None:
        self._settings = get_settings()
        self._session_factory = session_factory
        self._budget = budget_service

    def _build_client(self) -> AsyncAzureOpenAI:
        if not self._settings.is_openai_configured():
            raise ServiceConfigurationError(
                "Azure OpenAI is not configured. Set valid AZURE_OPENAI_ENDPOINT and "
                "AZURE_OPENAI_API_KEY values in .env.",
                error_code="OPENAI_NOT_CONFIGURED",
            )
        return AsyncAzureOpenAI(
            azure_endpoint=self._settings.normalized_azure_openai_endpoint(),
            api_key=self._settings.azure_openai_api_key,
            api_version=self._settings.azure_openai_api_version,
        )

    @retry(
        retry=retry_if_exception(_is_transient_openai_error),
        wait=wait_random_exponential(multiplier=1, min=1, max=12),
        stop=stop_after_attempt(4),
        reraise=True,
    )
    async def _call_embeddings(self, texts: list[str]):
        async with self._build_client() as client:
            all_items: list = []
            total_prompt_tokens = 0
            batch_size = 64
            for offset in range(0, len(texts), batch_size):
                batch = texts[offset : offset + batch_size]
                resp = await client.embeddings.create(
                    model=self._settings.azure_openai_embedding_deployment,
                    input=batch,
                )
                if resp.usage:
                    total_prompt_tokens += resp.usage.prompt_tokens
                for item in sorted(resp.data, key=lambda it: it.index):
                    all_items.append((offset + item.index, item.embedding))
            return all_items, total_prompt_tokens

    async def embed_texts(
        self,
        *,
        user_id: uuid.UUID,
        texts: list[str],
        document_id: uuid.UUID | None = None,
        correlation_id: str | None = None,
    ) -> list[list[float]]:
        if not texts:
            return []
        if not self._settings.is_openai_configured():
            raise ServiceConfigurationError(
                "Azure OpenAI is not configured. Set valid AZURE_OPENAI_ENDPOINT and "
                "AZURE_OPENAI_API_KEY values in .env.",
                error_code="OPENAI_NOT_CONFIGURED",
            )

        enc = _get_encoding()
        est_tokens = sum(max(1, _count_tokens(t, enc)) for t in texts)
        deployment = self._settings.azure_openai_embedding_deployment
        est_cost = estimate_llm_cost_micros(deployment, est_tokens, max_output_tokens=0)

        reservation = await self._budget.reserve(
            user_id=user_id,
            document_id=document_id,
            operation="embeddings",
            model_name=deployment,
            estimated_cost_micros=est_cost,
            correlation_id=correlation_id,
        )

        try:
            all_items, measured_tokens = await self._call_embeddings(texts)
            prompt_tokens = measured_tokens or est_tokens
            actual_cost = calculate_llm_cost_micros(
                model_name=deployment,
                prompt_tokens=prompt_tokens,
                completion_tokens=0,
            )
            await self._budget.settle(
                ledger_id=reservation.ledger_id,
                actual_cost_micros=actual_cost,
                prompt_tokens=prompt_tokens,
            )
            ordered = sorted(all_items, key=lambda pair: pair[0])
            return [vec for _, vec in ordered]
        except BaseException:
            await self._budget.refund(ledger_id=reservation.ledger_id)
            raise

    async def hybrid_retrieve_chunks(
        self,
        *,
        session: AsyncSession,
        user_id: uuid.UUID,
        document_id: uuid.UUID,
        query_text: str,
        query_embedding: list[float],
        top_n: int = 6,
    ) -> list[DocumentChunk]:
        """Retrieve top-10 vector + top-10 tsvector candidates filtered by tenant & document, fused via RRF."""
        dialect = session.bind.dialect.name if session.bind else "postgresql"

        if dialect == "postgresql":
            vec_stmt = (
                select(DocumentChunk.id)
                .where(
                    DocumentChunk.user_id == user_id,
                    DocumentChunk.document_id == document_id,
                    DocumentChunk.embedding.is_not(None),
                )
                .order_by(DocumentChunk.embedding.cosine_distance(query_embedding))
                .limit(10)
            )
            vec_res = await session.execute(vec_stmt)
            vec_ids = [row[0] for row in vec_res.all()]

            ts_query = func.websearch_to_tsquery("english", query_text)
            fts_stmt = (
                select(DocumentChunk.id)
                .where(
                    DocumentChunk.user_id == user_id,
                    DocumentChunk.document_id == document_id,
                    DocumentChunk.fts_vector.is_not(None),
                    DocumentChunk.fts_vector.op("@@")(ts_query),
                )
                .order_by(func.ts_rank_cd(DocumentChunk.fts_vector, ts_query).desc())
                .limit(10)
            )
            fts_res = await session.execute(fts_stmt)
            fts_ids = [row[0] for row in fts_res.all()]
        else:
            all_res = await session.execute(
                select(DocumentChunk).where(
                    DocumentChunk.user_id == user_id,
                    DocumentChunk.document_id == document_id,
                )
            )
            all_chunks = list(all_res.scalars().all())
            terms = [w.lower() for w in re.findall(r"[a-z0-9]+", query_text) if len(w) > 1]

            def cosine(a: list[float] | None, b: list[float]) -> float:
                if not a or len(a) != len(b):
                    return -1.0
                dot = sum(x * y for x, y in zip(a, b, strict=False))
                na = sum(x * x for x in a) ** 0.5
                nb = sum(y * y for y in b) ** 0.5
                return dot / (na * nb) if na > 0 and nb > 0 else -1.0

            vec_ranked = sorted(
                all_chunks, key=lambda c: cosine(c.embedding, query_embedding), reverse=True
            )[:10]
            vec_ids = [c.id for c in vec_ranked]

            def fts_score(chunk: DocumentChunk) -> int:
                low = chunk.content.lower()
                return sum(low.count(t) for t in terms)

            fts_ranked = sorted(
                [c for c in all_chunks if fts_score(c) > 0],
                key=fts_score,
                reverse=True,
            )[:10]
            fts_ids = [c.id for c in fts_ranked]

        fused_ids = compute_rrf_ranking(vec_ids, fts_ids, k=60, top_n=top_n)
        if not fused_ids:
            fallback_res = await session.execute(
                select(DocumentChunk)
                .where(
                    DocumentChunk.user_id == user_id,
                    DocumentChunk.document_id == document_id,
                )
                .order_by(DocumentChunk.chunk_index.asc())
                .limit(top_n)
            )
            return list(fallback_res.scalars().all())

        chunks_res = await session.execute(
            select(DocumentChunk).where(
                DocumentChunk.id.in_(fused_ids),
                DocumentChunk.user_id == user_id,
                DocumentChunk.document_id == document_id,
            )
        )
        chunks_by_id = {c.id: c for c in chunks_res.scalars().all()}
        return [chunks_by_id[cid] for cid in fused_ids if cid in chunks_by_id]

    async def prepare_chat_stream(
        self,
        *,
        user_id: uuid.UUID,
        document: Document,
        question: str,
        correlation_id: str | None = None,
    ) -> PreparedChatContext:
        """Perform embedding, RRF retrieval, and pre-flight AI budget reservation before SSE starts."""
        embeddings = await self.embed_texts(
            user_id=user_id,
            texts=[question],
            document_id=document.id,
            correlation_id=correlation_id,
        )
        query_vector = embeddings[0]

        async with self._session_factory() as session:
            retrieved_chunks = await self.hybrid_retrieve_chunks(
                session=session,
                user_id=user_id,
                document_id=document.id,
                query_text=question,
                query_embedding=query_vector,
                top_n=6,
            )
            sess_res = await session.execute(
                select(ChatSession).where(
                    ChatSession.user_id == user_id,
                    ChatSession.document_id == document.id,
                )
            )
            chat_session = sess_res.scalar_one_or_none()
            prior_messages: list[ChatMessage] = []
            if chat_session is not None:
                msg_res = await session.execute(
                    select(ChatMessage)
                    .where(ChatMessage.session_id == chat_session.id)
                    .order_by(ChatMessage.created_at.desc())
                    .limit(6)
                )
                prior_messages = list(reversed(list(msg_res.scalars().all())))

        metrics_payload = {
            "insurer_name": document.insurer_name,
            "plan_name": document.plan_name,
            "claim_number": document.claim_number,
            "statement_date": document.statement_date,
            "service_date_range": document.service_date_range,
            "provider_name": document.provider_name,
            "network_status": document.network_status,
            "metrics": document.extracted_metrics or {},
        }
        context_excerpts = "\n\n---\n\n".join(
            f"[Page {c.page_number}]"
            + (f" (Section: {c.section_title})" if c.section_title else "")
            + f"\n{c.content}"
            for c in retrieved_chunks
        )
        dynamic_context = (
            f"VERIFIED EOB SUMMARY JSON:\n{orjson.dumps(metrics_payload).decode('utf-8')}\n\n"
            f"RETRIEVED DOCUMENT EXCERPTS:\n{context_excerpts}"
        )

        messages: list[dict[str, str]] = [
            {"role": "system", "content": RAG_CHAT_STATIC_SYSTEM_PREFIX},
            {"role": "system", "content": dynamic_context},
        ]
        for msg in prior_messages:
            messages.append({"role": msg.role, "content": msg.content})
        messages.append({"role": "user", "content": question})

        enc = _get_encoding()
        est_input_tokens = sum(_count_tokens(m["content"], enc) + 8 for m in messages)
        max_output_tokens = 1200
        deployment = self._settings.azure_openai_chat_deployment
        est_cost = estimate_llm_cost_micros(deployment, est_input_tokens, max_output_tokens)

        reservation = await self._budget.reserve(
            user_id=user_id,
            document_id=document.id,
            operation="rag_chat",
            model_name=deployment,
            estimated_cost_micros=est_cost,
            correlation_id=correlation_id,
        )

        return PreparedChatContext(
            user_id=user_id,
            document_id=document.id,
            question=question,
            deployment=deployment,
            messages=messages,
            retrieved_chunks=retrieved_chunks,
            reservation=reservation,
            est_input_tokens=est_input_tokens,
            max_output_tokens=max_output_tokens,
        )

    async def stream_prepared_chat(self, ctx: PreparedChatContext) -> AsyncGenerator[str, None]:
        """Stream SSE tokens from Azure OpenAI, settle/refund budget, and persist conversation."""
        enc = _get_encoding()
        accumulated_parts: list[str] = []
        prompt_tokens = ctx.est_input_tokens
        completion_tokens = 0
        cached_tokens = 0
        settled = False
        usage_received = False

        try:
            async with self._build_client() as client:
                stream = await client.chat.completions.create(
                    model=ctx.deployment,
                    temperature=0.1,
                    max_completion_tokens=ctx.max_output_tokens,
                    messages=ctx.messages,  # type: ignore[arg-type]
                    stream=True,
                    stream_options={"include_usage": True},
                )
                async for chunk in stream:
                    if chunk.usage is not None:
                        usage_received = True
                        prompt_tokens = chunk.usage.prompt_tokens or ctx.est_input_tokens
                        completion_tokens = chunk.usage.completion_tokens or completion_tokens
                        details = getattr(chunk.usage, "prompt_tokens_details", None)
                        cached_tokens = (
                            (getattr(details, "cached_tokens", 0) or 0) if details else 0
                        )

                    if chunk.choices:
                        delta = chunk.choices[0].delta
                        token_text = delta.content if delta else None
                        if token_text:
                            accumulated_parts.append(token_text)
                            yield (
                                "event: token\ndata: "
                                + orjson.dumps({"delta": token_text}).decode("utf-8")
                                + "\n\n"
                            )

            full_answer = "".join(accumulated_parts).strip()
            if completion_tokens == 0 and full_answer:
                completion_tokens = _count_tokens(full_answer, enc)

            actual_cost = calculate_llm_cost_micros(
                model_name=ctx.deployment,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cached_tokens=cached_tokens,
            )
            await self._budget.settle(
                ledger_id=ctx.reservation.ledger_id,
                actual_cost_micros=actual_cost,
                prompt_tokens=prompt_tokens,
                cached_tokens=cached_tokens,
                completion_tokens=completion_tokens,
            )
            settled = True

            citations = extract_citations_from_answer(full_answer, ctx.retrieved_chunks)

            async with self._session_factory() as session, session.begin():
                # Serialize first-session creation across simultaneous chat requests.
                # A deleted document must not acquire orphaned conversation records.
                document_id = await session.scalar(
                    select(Document.id).where(
                        Document.id == ctx.document_id, Document.user_id == ctx.user_id
                    ).with_for_update()
                )
                if document_id is None:
                    raise ValueError("Document was deleted during chat")
                sess_res = await session.execute(
                    select(ChatSession).where(
                        ChatSession.user_id == ctx.user_id,
                        ChatSession.document_id == ctx.document_id,
                    )
                )
                db_session = sess_res.scalar_one_or_none()
                if db_session is None:
                    db_session = ChatSession(
                        user_id=ctx.user_id,
                        document_id=ctx.document_id,
                    )
                    session.add(db_session)
                    await session.flush()

                user_msg = ChatMessage(
                    session_id=db_session.id,
                    user_id=ctx.user_id,
                    document_id=ctx.document_id,
                    role="user",
                    content=ctx.question,
                    citations=[],
                )
                assistant_msg = ChatMessage(
                    session_id=db_session.id,
                    user_id=ctx.user_id,
                    document_id=ctx.document_id,
                    role="assistant",
                    content=full_answer,
                    citations=[c.model_dump() for c in citations],
                )
                session.add_all([user_msg, assistant_msg])

            done_payload = {
                "content": full_answer,
                "citations": [c.model_dump() for c in citations],
                "actual_cost_micros": actual_cost,
            }
            yield f"event: done\ndata: {orjson.dumps(done_payload).decode('utf-8')}\n\n"
        except BaseException as exc:
            if not settled:
                # Client disconnects must not refund already-generated, billable output.
                # Shield cleanup from the SSE request's cancellation scope.
                with CancelScope(shield=True):
                    if accumulated_parts or usage_received:
                        if not usage_received:
                            completion_tokens = _count_tokens("".join(accumulated_parts), enc)
                        await self._budget.settle(
                            ledger_id=ctx.reservation.ledger_id,
                            actual_cost_micros=calculate_llm_cost_micros(
                                ctx.deployment, prompt_tokens, completion_tokens, cached_tokens
                            ),
                            prompt_tokens=prompt_tokens,
                            cached_tokens=cached_tokens,
                            completion_tokens=completion_tokens,
                        )
                    else:
                        await self._budget.refund(ledger_id=ctx.reservation.ledger_id)
            if isinstance(exc, Exception):
                logger.exception(
                    "Chat streaming error",
                    extra={"document_id": str(ctx.document_id), "user_id": str(ctx.user_id)},
                )
                err_payload = {
                    "error_code": "CHAT_STREAM_FAILED",
                    "message": "Unable to generate response right now.",
                }
                yield f"event: error\ndata: {orjson.dumps(err_payload).decode('utf-8')}\n\n"
            else:
                raise
