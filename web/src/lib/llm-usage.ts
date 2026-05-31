/**
 * Fetcher + types for the fork-owned LLM usage dashboard.
 *
 * Phase 1 of the LLM usage dashboard. See
 * `fork/dev/plans/2026-05-31_llm-usage-tracking-phase1.md`.
 */

import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";

export interface UserUsageSummary {
  /**
   * The user's UUID. `null` for the System bucket — events with no chat
   * session (background workers: indexing, KG extraction, embed_passage,
   * etc.).
   */
  user_id: string | null;
  email: string | null;
  total_input_tokens: number;
  total_output_tokens: number;
  total_cost_cents: number;
  call_count: number;
}

export interface UseLLMUsageSummaryParams {
  /** ISO 8601 timestamp (defaults to last 7 days on the server). */
  start: string;
  /** ISO 8601 timestamp (defaults to "now" on the server). */
  end: string;
}

export function buildLLMUsageSummaryUrl({
  start,
  end,
}: UseLLMUsageSummaryParams): string {
  const params = new URLSearchParams({ start, end });
  return `/api/admin/llm-usage/summary?${params.toString()}`;
}

export function useLLMUsageSummary(params: UseLLMUsageSummaryParams) {
  return useSWR<UserUsageSummary[]>(
    buildLLMUsageSummaryUrl(params),
    errorHandlingFetcher
  );
}

/**
 * Format cents (which can be sub-cent precision in the API) as a human
 * dollar value. Phase 1's API returns cents to 6 decimals; we round to
 * 4 decimals here so single embed-query rows stay non-zero in the UI.
 */
export function formatCostCents(cents: number): string {
  if (cents === 0) return "$0";
  if (cents < 1) return `$${(cents / 100).toFixed(4)}`;
  return `$${(cents / 100).toFixed(2)}`;
}
