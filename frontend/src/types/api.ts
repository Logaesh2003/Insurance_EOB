export type NetworkStatus = "IN_NETWORK" | "OUT_OF_NETWORK" | "MIXED" | "UNKNOWN";

export type DocumentStatus =
  | "INITIATED"
  | "UPLOADED"
  | "QUEUED"
  | "EXTRACTING"
  | "ANALYZING"
  | "INDEXING"
  | "READY"
  | "FAILED"
  | "EXPIRED";

export interface QuotaSummary {
  documents_used: number;
  documents_limit: number;
  ai_spent_micros: number;
  ai_reserved_micros: number;
  ai_budget_limit_micros: number;
  ai_remaining_micros: number;
}

export interface UserProfile {
  id: string;
  username: string;
  created_at: string;
  quotas: QuotaSummary;
}

export interface AuthResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  user: UserProfile;
}

export interface EOBMetrics {
  total_billed: number;
  network_discount: number;
  allowed_amount: number;
  insurance_paid: number;
  deductible_applied: number;
  copay_applied: number;
  coinsurance_applied: number;
  patient_responsibility: number;
  effective_coverage_pct: number;
  total_member_savings: number;
  deductible_ytd: number | null;
  deductible_limit: number | null;
  oop_max_ytd: number | null;
  oop_max_limit: number | null;
}

export interface BenefitAppliedItem {
  title: string;
  description: string;
  amount_saved: number | null;
}

export interface OwedComponentItem {
  component: string;
  amount: number;
  explanation: string;
}

export interface AlertActionItem {
  severity: "info" | "warning" | "alert";
  title: string;
  description: string;
  suggested_action: string;
}

export interface BenefitsSummary {
  plain_english_summary: string;
  key_benefits_applied: BenefitAppliedItem[];
  why_you_owe_breakdown: OwedComponentItem[];
  alerts_and_action_items: AlertActionItem[];
}

export interface EOBLineItem {
  id: string;
  line_number: number;
  service_date: string | null;
  cpt_code: string | null;
  description: string;
  billed_amount: number;
  allowed_amount: number;
  insurance_paid: number;
  deductible_amount: number;
  copay_amount: number;
  coinsurance_amount: number;
  patient_responsibility: number;
  status: "COVERED" | "PARTIAL" | "DENIED";
  remark_code: string | null;
  remark_explanation: string | null;
  page_number: number;
}

export interface DocumentSummary {
  id: string;
  filename: string;
  sha256_hash: string;
  file_size_bytes: number;
  page_count: number | null;
  status: DocumentStatus;
  error_message: string | null;
  insurer_name: string | null;
  plan_name: string | null;
  claim_number: string | null;
  statement_date: string | null;
  service_date_range: string | null;
  provider_name: string | null;
  network_status: NetworkStatus | null;
  created_at: string;
  updated_at: string;
}

export interface DocumentDetail extends DocumentSummary {
  extracted_metrics: EOBMetrics | null;
  benefits_summary: BenefitsSummary | null;
  line_items: EOBLineItem[];
}

export interface InitiateUploadResponse {
  document: DocumentSummary;
  upload_url: string | null;
  upload_headers: Record<string, string>;
  deduplicated: boolean;
  expires_at: string | null;
}

export interface ConfirmUploadResponse {
  document: DocumentSummary;
  queued: boolean;
  correlation_id: string | null;
}

export interface ChatCitation {
  page_number: number;
  section_title: string | null;
  snippet: string;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations: ChatCitation[];
  created_at: string;
}

export interface ChatHistoryResponse {
  session_id: string | null;
  document_id: string;
  messages: ChatMessage[];
}

export interface ChunkCitationSnippet {
  page_number: number;
  section_title: string | null;
  content: string;
}

export interface ApiErrorPayload {
  error_code: string;
  message: string;
  details?: Record<string, unknown>;
}
