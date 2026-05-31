"use client";

/**
 * Admin LLM usage dashboard.
 *
 * Phase 1 of the LLM usage dashboard. See
 * `fork/dev/plans/2026-05-31_llm-usage-tracking-phase1.md`.
 *
 * Single grouped-by-user table over a date range. Background-worker rows
 * (those without a chat session) collapse into a single "System" row,
 * giving immediate visibility into internal-expense LLM cost.
 *
 * Phase 2 layers on filters (model, flow, tier), time-series charts,
 * pricing overrides, tiers, and budgets.
 */

import { useMemo, useState } from "react";

import * as SettingsLayouts from "@/layouts/settings-layouts";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { Section } from "@/layouts/general-layouts";
import {
  formatCostCents,
  useLLMUsageSummary,
  type UserUsageSummary,
} from "@/lib/llm-usage";
import InputDatePicker from "@/refresh-components/inputs/InputDatePicker";
import { ThreeDotsLoader } from "@/components/Loading";
import { Table, Text, createTableColumns } from "@opal/components";

const route = ADMIN_ROUTES.LLM_USAGE;

const SYSTEM_ROW_ID = "__system__";

interface UsageRow extends UserUsageSummary {
  rowId: string;
  displayLabel: string;
}

const tc = createTableColumns<UsageRow>();

function startOfDayUtc(date: Date): Date {
  const d = new Date(date);
  d.setUTCHours(0, 0, 0, 0);
  return d;
}

function endOfDayUtc(date: Date): Date {
  const d = new Date(date);
  d.setUTCHours(23, 59, 59, 999);
  return d;
}

function defaultStart(): Date {
  const d = new Date();
  d.setUTCDate(d.getUTCDate() - 7);
  return startOfDayUtc(d);
}

function defaultEnd(): Date {
  return endOfDayUtc(new Date());
}

function TextCell({ children }: { children: string | number }) {
  return (
    <Text font="secondary-body" color="text-05" nowrap>
      {String(children)}
    </Text>
  );
}

function Main() {
  const [start, setStart] = useState<Date | null>(defaultStart());
  const [end, setEnd] = useState<Date | null>(defaultEnd());

  const params = useMemo(() => {
    const startIso = (start ?? defaultStart()).toISOString();
    // Push end-of-day so the calendar's selected date includes its full day.
    const endDate = end ? endOfDayUtc(end) : defaultEnd();
    return { start: startIso, end: endDate.toISOString() };
  }, [start, end]);

  const { data, error, isLoading } = useLLMUsageSummary(params);

  const rows: UsageRow[] = useMemo(() => {
    if (!data) return [];
    return data.map((entry) => ({
      ...entry,
      rowId: entry.user_id ?? SYSTEM_ROW_ID,
      displayLabel: entry.user_id
        ? entry.email ?? "(unknown user)"
        : "System (background workers)",
    }));
  }, [data]);

  const columns = useMemo(
    () => [
      tc.displayColumn({
        id: "user",
        header: "User",
        width: { weight: 32, minWidth: 220 },
        cell: (row) => (
          <Text
            font="secondary-action"
            color={row.user_id ? "text-05" : "text-03"}
            nowrap
          >
            {row.displayLabel}
          </Text>
        ),
      }),
      tc.displayColumn({
        id: "calls",
        header: "Calls",
        width: { weight: 10, minWidth: 80 },
        cell: (row) => <TextCell>{row.call_count.toLocaleString()}</TextCell>,
      }),
      tc.displayColumn({
        id: "input",
        header: "Input tokens",
        width: { weight: 16, minWidth: 130 },
        cell: (row) => (
          <TextCell>{row.total_input_tokens.toLocaleString()}</TextCell>
        ),
      }),
      tc.displayColumn({
        id: "output",
        header: "Output tokens",
        width: { weight: 16, minWidth: 130 },
        cell: (row) => (
          <TextCell>{row.total_output_tokens.toLocaleString()}</TextCell>
        ),
      }),
      tc.displayColumn({
        id: "cost",
        header: "Cost",
        width: { weight: 14, minWidth: 110 },
        cell: (row) => <TextCell>{formatCostCents(row.total_cost_cents)}</TextCell>,
      }),
    ],
    []
  );

  return (
    <Section gap={1.5} alignItems="stretch" height="auto">
      <Section direction="row" gap={1} alignItems="end" height="auto">
        <Section gap={0.25} alignItems="stretch" height="auto">
          <Text font="secondary-action" color="text-03">
            Start
          </Text>
          <InputDatePicker
            selectedDate={start}
            setSelectedDate={setStart}
            maxDate={end ?? defaultEnd()}
          />
        </Section>
        <Section gap={0.25} alignItems="stretch" height="auto">
          <Text font="secondary-action" color="text-03">
            End
          </Text>
          <InputDatePicker
            selectedDate={end}
            setSelectedDate={setEnd}
            maxDate={defaultEnd()}
          />
        </Section>
      </Section>

      {isLoading && <ThreeDotsLoader />}

      {error && (
        <Text font="main-ui-body" color="text-03">
          Failed to load usage summary.
        </Text>
      )}

      {!isLoading && !error && rows.length === 0 && (
        <Text font="main-ui-body" color="text-03">
          No LLM usage recorded in this date range.
        </Text>
      )}

      {!isLoading && !error && rows.length > 0 && (
        <Table data={rows} columns={columns} getRowId={(row) => row.rowId} />
      )}
    </Section>
  );
}

export default function Page() {
  return (
    <SettingsLayouts.Root width="lg">
      <SettingsLayouts.Header
        icon={route.icon}
        title={route.title}
        description="LLM cost and token usage grouped by user. Background-worker activity (indexing, KG extraction, embeddings) appears under the System row."
        divider
      />
      <SettingsLayouts.Body>
        <Main />
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
