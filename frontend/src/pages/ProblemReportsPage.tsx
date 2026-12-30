import { Bug, ChevronDown, ChevronRight, Plus, Search } from "lucide-react";
import { useEffect, useState } from "react";
import toast from "react-hot-toast";

import {
  Badge, Button, Card, DatePicker, EmptyState, ErrorState, Input, Modal, PageHeader, Skeleton,
} from "@/components/ui";
import { useAuth } from "@/hooks/useAuth";
import { useOpenFromLink } from "@/hooks/useOpenFromLink";
import {
  useCreateReport, useProblemReports, useTriageReport,
  type NewReport, type Option, type ProblemReport, type ReportFilters, type ReportSeverity, type ReportStatus,
} from "@/hooks/useProblemReports";
import { describeDevice } from "@/lib/activity";
import { getErrorMessage } from "@/lib/apiError";
import { cn } from "@/lib/cn";

const fieldCls =
  "w-full rounded-md border border-border bg-surface px-3 py-2.5 text-sm text-content placeholder:text-content-muted focus:border-teal-600 focus:outline-none focus:ring-2 focus:ring-ring/25";
const labelCls = "mb-1 block text-[11px] font-medium uppercase tracking-[0.14em] text-ink-500";

const STATUS_TONE = { new: "coral", in_progress: "partial", fixed: "paid", declined: "neutral" } as const satisfies
  Record<ReportStatus, string>;
const SEVERITY_TONE = { urgent: "unpaid", normal: "neutral", minor: "neutral" } as const satisfies
  Record<ReportSeverity, string>;
const SEVERITY_HINT: Record<string, string> = {
  urgent: "I can't work, or money is wrong",
  normal: "Something is wrong",
  minor: "Small, can wait",
};

const when = (iso: string) =>
  new Date(iso).toLocaleString("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });

function Select({ id, label, value, onChange, all, options }: {
  id: string; label: string; value: string; onChange: (v: string) => void; all: string; options: Option[];
}) {
  return (
    <div className="min-w-0">
      <label htmlFor={id} className={labelCls}>{label}</label>
      <select id={id} value={value} onChange={(e) => onChange(e.target.value)} className={fieldCls}>
        <option value="">{all}</option>
        {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    </div>
  );
}

const BLANK: NewReport = { title: "", description: "", area: "", severity: "normal" };

function ReportForm({ open, onClose, areas, severities }: {
  open: boolean; onClose: () => void; areas: Option[]; severities: Option[];
}) {
  const [form, setForm] = useState<NewReport>(BLANK);
  const create = useCreateReport();
  const set = (patch: Partial<NewReport>) => setForm((f) => ({ ...f, ...patch }));
  const ready = form.title.trim() && form.description.trim() && form.area;

  const submit = async () => {
    try {
      await create.mutateAsync(form);
      toast.success("Report sent");
      setForm(BLANK);
      onClose();
    } catch (e) {
      toast.error(getErrorMessage(e, "Could not send the report"));
    }
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Report a problem"
      closeOnBackdrop={false}
      footer={
        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button type="submit" form="problem-form" disabled={!ready || create.isPending}>
            {create.isPending ? "Sending…" : "Send report"}
          </Button>
        </div>
      }
    >
      <form
        id="problem-form"
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (ready && !create.isPending) void submit();
        }}
      >
        <div>
          <label htmlFor="problem-title" className={labelCls}>What is wrong?</label>
          <input
            id="problem-title" className={fieldCls} maxLength={150} value={form.title}
            onChange={(e) => set({ title: e.target.value })}
            placeholder="e.g. The total on a statement is wrong"
          />
        </div>
        <div>
          <label htmlFor="problem-area" className={labelCls}>Where did you see it?</label>
          <select id="problem-area" className={fieldCls} value={form.area} onChange={(e) => set({ area: e.target.value })}>
            <option value="" disabled>Choose a section</option>
            {areas.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </div>
        <fieldset>
          <legend className={labelCls}>How serious is it?</legend>
          <div className="grid gap-2 sm:grid-cols-3">
            {severities.map((o) => (
              <label
                key={o.value}
                className={cn(
                  "flex cursor-pointer items-start gap-2 rounded-md border px-3 py-2.5 text-sm",
                  form.severity === o.value ? "border-teal-600 bg-info-soft" : "border-border hover:bg-hover",
                )}
              >
                <input
                  type="radio" name="problem-severity" className="mt-1" value={o.value}
                  checked={form.severity === o.value} onChange={() => set({ severity: o.value })}
                />
                <span className="min-w-0">
                  <span className="block font-medium text-content">{o.label}</span>
                  <span className="block text-xs text-content-muted">{SEVERITY_HINT[o.value]}</span>
                </span>
              </label>
            ))}
          </div>
        </fieldset>
        <div>
          <label htmlFor="problem-description" className={labelCls}>What happened?</label>
          <textarea
            id="problem-description" className={fieldCls} rows={6} maxLength={5000} value={form.description}
            onChange={(e) => set({ description: e.target.value })}
            placeholder="What you did, what you saw, and what you expected. Name the unit or tenant if there is one."
          />
        </div>
      </form>
    </Modal>
  );
}

/** The superadmin's half: move it along, and tell the reporter. */
function Triage({ report, statuses }: { report: ProblemReport; statuses: Option[] }) {
  const [status, setStatus] = useState<ReportStatus>(report.status);
  const [reply, setReply] = useState(report.reply);
  const triage = useTriageReport();
  const changed = status !== report.status || reply !== report.reply;

  const save = async () => {
    try {
      await triage.mutateAsync({ id: report.id, status, reply });
      toast.success("Report updated");
    } catch (e) {
      toast.error(getErrorMessage(e, "Could not update the report"));
    }
  };

  return (
    <div className="mt-3 space-y-3 border-t border-border pt-3">
      <div className="sm:max-w-xs">
        <label htmlFor={`status-${report.id}`} className={labelCls}>Status</label>
        <select
          id={`status-${report.id}`} className={fieldCls} value={status}
          onChange={(e) => setStatus(e.target.value as ReportStatus)}
        >
          {statuses.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
      </div>
      <div>
        <label htmlFor={`reply-${report.id}`} className={labelCls}>Reply to {report.reported_by_name}</label>
        <textarea
          id={`reply-${report.id}`} className={fieldCls} rows={3} maxLength={5000} value={reply}
          onChange={(e) => setReply(e.target.value)}
          placeholder="What was fixed, or what you need to know"
        />
      </div>
      <Button size="sm" onClick={() => void save()} disabled={!changed || triage.isPending}>
        {triage.isPending ? "Saving…" : "Save"}
      </Button>
    </div>
  );
}

function ReportRow({ report, triages, statuses }: { report: ProblemReport; triages: boolean; statuses: Option[] }) {
  const [open, setOpen] = useState(false);
  const meta = [`#${report.id}`, report.area_display, triages && report.reported_by_name, when(report.created_at)];

  return (
    <li className="py-3.5">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="flex w-full items-start gap-2 text-left"
      >
        {open ? <ChevronDown className="mt-1 h-4 w-4 shrink-0 text-content-muted" />
          : <ChevronRight className="mt-1 h-4 w-4 shrink-0 text-content-muted" />}
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="min-w-0 break-words text-sm font-medium text-content">{report.title}</span>
            <Badge tone={STATUS_TONE[report.status]} withDot>{report.status_display}</Badge>
            {report.severity !== "normal" && (
              <Badge tone={SEVERITY_TONE[report.severity]}>{report.severity_display}</Badge>
            )}
          </span>
          <span className="mt-0.5 block break-words text-xs text-content-muted">{meta.filter(Boolean).join(" · ")}</span>
        </span>
      </button>

      {open && (
        <div className="ml-6 mt-2 rounded-md bg-surface-sunk px-3 py-3">
          <p className="whitespace-pre-wrap break-words text-sm text-content">{report.description}</p>
          {triages && describeDevice(report.user_agent) && (
            <p className="mt-2 text-xs text-content-muted">Reported from {describeDevice(report.user_agent)}</p>
          )}
          {triages ? (
            <Triage key={report.updated_at} report={report} statuses={statuses} />
          ) : report.reply ? (
            <div className="mt-3 border-t border-border pt-3">
              <p className={labelCls}>Reply</p>
              <p className="whitespace-pre-wrap break-words text-sm text-content">{report.reply}</p>
            </div>
          ) : null}
        </div>
      )}
    </li>
  );
}

export default function ProblemReportsPage() {
  const { user } = useAuth();
  // The superadmin gets everyone's reports and works through them.
  const triages = Boolean(user?.is_superuser);
  const [filters, setFilters] = useState<ReportFilters>({});
  const [search, setSearch] = useState("");
  const [writing, setWriting] = useState(false);
  useOpenFromLink(() => setWriting(true));

  useEffect(() => {
    const t = window.setTimeout(() => {
      const q = search.trim() || undefined;
      setFilters((f) => (f.q === q ? f : { ...f, q }));
    }, 300);
    return () => window.clearTimeout(t);
  }, [search]);

  const { data, isLoading, isError, refetch, fetchNextPage, hasNextPage, isFetchingNextPage } =
    useProblemReports(filters);
  const head = data?.pages[0];
  const options = head?.options;
  const counts = head?.counts;
  const reports = data?.pages.flatMap((p) => p.results) ?? [];
  const set = (patch: Partial<ReportFilters>) => setFilters((f) => ({ ...f, ...patch }));
  const filtered = Object.values(filters).some(Boolean);

  const tabs: { value: ReportFilters["status"]; label: string; count?: number }[] = [
    { value: undefined, label: "All", count: counts && Object.values(counts).reduce((a, b) => a + b, 0) },
    { value: "open", label: "Open", count: counts && counts.new + counts.in_progress },
    ...(options?.status ?? []).map((o) => ({
      value: o.value as ReportStatus, label: o.label, count: counts?.[o.value as ReportStatus],
    })),
  ];

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Support"
        title="Problem Reports"
        description={
          triages
            ? "Problems people have reported. Update the status and reply so they know where it stands."
            : "Tell the superadmin when something looks wrong, and follow what happens to it here."
        }
        actions={<Button onClick={() => setWriting(true)} disabled={!options}><Plus className="h-4 w-4" /> Report a problem</Button>}
      />

      <Card padding="sm">
        <div role="group" aria-label="Status" className="mb-4 flex flex-wrap gap-2">
          {tabs.map((t) => (
            <button
              key={t.label}
              type="button"
              aria-pressed={filters.status === t.value}
              onClick={() => set({ status: t.value })}
              className={cn(
                "rounded-full border px-3 py-1.5 text-sm font-medium transition-colors",
                filters.status === t.value
                  ? "border-navy-800 bg-navy-800 text-white"
                  : "border-border text-content-secondary hover:bg-hover",
              )}
            >
              {t.label}{t.count !== undefined && <span className="ml-1.5 tabular-nums opacity-70">{t.count}</span>}
            </button>
          ))}
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <div className="min-w-0">
            <label htmlFor="problem-search" className={labelCls}>Search</label>
            <Input
              id="problem-search" value={search} onChange={(e) => setSearch(e.target.value)}
              placeholder="Words in the report…" leftIcon={<Search className="h-4 w-4" />}
            />
          </div>
          <Select id="filter-area" label="Section" all="Every section" value={filters.area ?? ""}
            options={options?.area ?? []} onChange={(v) => set({ area: v || undefined })} />
          <Select id="filter-severity" label="How serious" all="Any" value={filters.severity ?? ""}
            options={options?.severity ?? []} onChange={(v) => set({ severity: v || undefined })} />
          {triages && (
            <Select id="filter-reporter" label="Reported by" all="Everyone" value={filters.reporter ?? ""}
              options={options?.reporter ?? []} onChange={(v) => set({ reporter: v || undefined })} />
          )}
          <DatePicker label="From" value={filters.date_from ?? ""} wrapperClassName="min-w-0"
            onChange={(e) => set({ date_from: e.target.value || undefined })} />
          <DatePicker label="To" value={filters.date_to ?? ""} wrapperClassName="min-w-0"
            onChange={(e) => set({ date_to: e.target.value || undefined })} />
        </div>
        {filtered && (
          <div className="mt-3 flex justify-end">
            <Button variant="ghost" size="sm" onClick={() => { setSearch(""); setFilters({}); }}>Clear filters</Button>
          </div>
        )}
      </Card>

      <Card padding="sm">
        {isLoading ? (
          <div className="space-y-2">{Array.from({ length: 4 }).map((_, i) => <Skeleton key={i} className="h-14" />)}</div>
        ) : isError ? (
          <ErrorState title="The reports could not be loaded." onRetry={() => void refetch()} />
        ) : !reports.length ? (
          <EmptyState
            icon={<Bug className="h-5 w-5" />}
            title={filtered ? "Nothing matches these filters" : "No problems reported"}
            description={filtered ? "Try other filters, or clear them." : "Reports appear here once they are sent."}
          />
        ) : (
          <>
            <ul className="divide-y divide-border">
              {reports.map((r) => (
                <ReportRow key={r.id} report={r} triages={triages} statuses={options?.status ?? []} />
              ))}
            </ul>
            {hasNextPage && (
              <div className="flex justify-center pt-3">
                <Button variant="outline" onClick={() => void fetchNextPage()} disabled={isFetchingNextPage}>
                  {isFetchingNextPage ? "Loading…" : "Show older"}
                </Button>
              </div>
            )}
          </>
        )}
      </Card>

      <ReportForm open={writing && Boolean(options)} onClose={() => setWriting(false)}
        areas={options?.area ?? []} severities={options?.severity ?? []} />
    </div>
  );
}
