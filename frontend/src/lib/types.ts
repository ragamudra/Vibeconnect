export type Status = "unverified" | "verified" | "disputed" | "rejected" | "corrected";

export interface PersonSummary {
  id: string; slug: string; display_name: string; headline: string; summary: string; location: string;
  linkedin_url: string; aliases: string[]; visibility: "private" | "public_demo"; research_status: string;
  root_entity_id: string; is_owner: boolean; can_edit: boolean; is_admin?: boolean;
  stats: { entities: number; entities_by_type: Record<string, number>; relationships: number; sources: number;
    claims: number; evidence_unreviewed: number; evidence_verified: number; disputed_claims: number };
}

export interface SourceRef {
  id: string; url: string; title: string; publisher: string; source_type: string;
  published_date: string | null; retrieval_method: string;
  fetch_status?: string; fetch_error?: string; about_person?: string; extraction_status?: string; has_text?: boolean;
}

export interface ResearchJob {
  id: string; kind: string; status: "queued" | "running" | "done" | "failed"; stage: string; progress: number;
  counts: Record<string, number>; log: string[]; error: string; created_at: string; finished_at: string | null;
  cost?: JobCost; profile_cost?: ProfileCost;
}

export interface LlmCost { model: string; priced: boolean; usd: number;
  tokens: { input: number; output: number; cache_read: number; cache_write: number } }
export interface JobCost { llm: LlmCost; llm_calls: number; llm_cache_hits: number; search_credits: number;
  bigquery_gb: number; bigquery_usd_if_billed: number; youtube_units: number; usd: number }
export interface ProfileCost { usd: number; search_credits: number; bigquery_gb: number; youtube_units: number; runs: number }

export interface Health {
  search: { provider: string; available: boolean }; llm: { provider: string; available: boolean };
  embeddings: { provider: string; available: boolean };
}

export interface EvidenceItem {
  id: string; subject_type: string; subject_id: string; excerpt: string; excerpt_is_verbatim: boolean;
  confidence: number; status: Status; reviewer_note: string; reviewed_at: string | null; source: SourceRef;
  subject_label?: string; is_opinion?: boolean;
}

export interface GraphNode { data: { id: string; label: string; type: string; status: Status; confidence: number;
  evidence_count: number; is_root: boolean } }
export interface GraphEdge { data: { id: string; source: string; target: string; type: string; label: string;
  status: Status; confidence: number; start_date: string | null; end_date: string | null; evidence_count: number } }
export interface Graph { person_id: string; nodes: GraphNode[]; edges: GraphEdge[];
  stats: { nodes: number; edges: number; by_type: Record<string, number> } }

export interface EntityRef { id: string; name: string; type: string }
export interface Relationship { id: string; type: string; label: string; start_date: string | null;
  end_date: string | null; status: Status; confidence: number; source: EntityRef; target: EntityRef;
  attributes: Record<string, unknown>; evidence: EvidenceItem[] }
export interface Claim { id: string; kind: string; topic: string; text: string; conflict_key: string | null;
  status: Status; confidence: number; evidence: EvidenceItem[] }
export interface EntityDetail {
  entity: { id: string; type: string; name: string; description: string; attributes: Record<string, unknown>;
    status: Status; confidence: number };
  evidence: EvidenceItem[]; relationships: Relationship[]; claims: Claim[];
}

export interface Candidate {
  id: string; kind: "existing_profile" | "linkedin" | "web_result"; display_name: string; headline: string;
  location: string; score: number; reasons: string[]; person_id?: string; slug?: string; visibility?: string;
  evidence: { url: string; title: string; snippet: string; published_date: string | null }[];
}
export interface IdentitySearchResult {
  search_id: string; provider: string; candidates: Candidate[];
  query: { name: string; linkedin_url: string; location: string; organisation: string; effective_name: string;
    ambiguous: boolean; search_available: boolean };
}

export type SectionKind = "documented_fact" | "reported_claim" | "source_excerpt" | "ai_interpretation" | "prediction" | "simulated_argument" | "notice";
export interface AnswerSection { kind: SectionKind; text: string; citations: EvidenceItem[]; conflict?: boolean;
  assumptions?: string[]; uncertainty?: string }
export interface ChatAnswer { question_type: string; mode: string;
  sections: AnswerSection[]; warnings: string[]; follow_ups?: string[] }

// ---- admin ----
export interface AdminProfile extends PersonSummary {
  evidence: { unverified: number; verified: number; corrected: number; rejected: number };
  research_cost: ProfileCost | null;
  chat: {
    questions: number; questions_today: number; usd: number; days: number; store: string;
    // store "synced": the published site's numbers, copied into the Mac's database (services/usage_sync.py)
    visitors?: number | null; visitors_today?: number; fallbacks?: number; synced_at?: string | null;
    sync_ok?: boolean; all_time?: { questions: number; usd: number; since: string | null };
    daily?: { day: string; questions: number; visitors: number; fallbacks: number; usd: number }[];
  };
  total_usd: number;
  last_job: { status: string; created_at: string; finished_at: string | null } | null;
}
export interface MergeCard { id: string; name: string; type: string; links: number; aliases: string[]; quotes: EvidenceItem[] }
export interface MergeSuggestion { reason: string; a: MergeCard; b: MergeCard }
export interface AttentionOption { subject_type: string; id: string; text: string; date: string | null; quotes: EvidenceItem[] }
export interface AttentionItem { kind: "conflict" | "weak_fact"; title: string; why: string;
  subject_type?: string; id?: string; quotes?: EvidenceItem[]; options?: AttentionOption[] }
