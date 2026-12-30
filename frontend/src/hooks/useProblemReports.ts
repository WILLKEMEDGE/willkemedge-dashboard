import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/lib/api";

export type ReportStatus = "new" | "in_progress" | "fixed" | "declined";
export type ReportSeverity = "urgent" | "normal" | "minor";

export interface ProblemReport {
  id: number;
  title: string;
  description: string;
  area: string;
  area_display: string;
  severity: ReportSeverity;
  severity_display: string;
  status: ReportStatus;
  status_display: string;
  reply: string;
  reported_by: number;
  reported_by_name: string;
  user_agent: string;
  created_at: string;
  updated_at: string;
  closed_at: string | null;
}

export interface ReportFilters {
  /** One status, or "open" for new and being fixed. */
  status?: ReportStatus | "open";
  severity?: string;
  area?: string;
  reporter?: string;
  /** ISO YYYY-MM-DD. */
  date_from?: string;
  date_to?: string;
  q?: string;
}

export interface Option {
  value: string;
  label: string;
}

interface ReportPage {
  results: ProblemReport[];
  next_before: number | null;
  /** Of everything this person can see, whatever the filters. */
  counts: Record<ReportStatus, number>;
  options: Record<"area" | "severity" | "status" | "reporter", Option[]>;
}

const KEY = ["problem-reports"];
const URL = "/problem-reports/";

export function useProblemReports(filters: ReportFilters) {
  return useInfiniteQuery({
    queryKey: [...KEY, "list", filters],
    queryFn: async ({ pageParam }) => {
      const params: Record<string, string | number> = {};
      for (const [k, v] of Object.entries(filters)) if (v) params[k] = v;
      if (pageParam) params.before = pageParam;
      return (await api.get<ReportPage>(URL, { params })).data;
    },
    initialPageParam: null as number | null,
    getNextPageParam: (last) => last.next_before,
    // Keep the filters' choices and the tab counts on screen while a new filter loads.
    placeholderData: (previous) => previous,
  });
}

/** How many reports wait on the superadmin, for the dashboard. */
export function useOpenReportCounts(enabled: boolean) {
  return useQuery({
    queryKey: [...KEY, "open"],
    enabled,
    queryFn: async () => {
      const { data } = await api.get<ReportPage>(URL, { params: { status: "open" } });
      return { new: data.counts.new, inProgress: data.counts.in_progress };
    },
  });
}

export interface NewReport {
  title: string;
  description: string;
  area: string;
  severity: string;
}

export function useCreateReport() {
  const qc = useQueryClient();
  return useMutation<ProblemReport, Error, NewReport>({
    mutationFn: async (body) => (await api.post<ProblemReport>(URL, body)).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
}

export function useTriageReport() {
  const qc = useQueryClient();
  return useMutation<ProblemReport, Error, { id: number; status: ReportStatus; reply: string }>({
    mutationFn: async ({ id, ...body }) => (await api.patch<ProblemReport>(`${URL}${id}/`, body)).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
}
