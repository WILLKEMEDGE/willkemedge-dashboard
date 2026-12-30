/**
 * TenantsPage — tenant roster.
 * - Building / status / payment / KYC filters
 * - Rows and mobile cards navigate to the full tenant detail page (/tenants/:id)
 * - Per-tenant "Remind" (SMS / Email) for anyone in arrears
 * - Tick tenants to email them their rent statement as a PDF. Only tenants with
 *   an email address on file can be selected; the monthly run that covers
 *   everyone lives in payments.tasks.send_monthly_statements.
 */
import { zodResolver } from "@hookform/resolvers/zod";
import {
  BellRing, ChevronDown, Download, Mail, Phone, Plus, Search, UserPlus, X,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useForm } from "react-hook-form";
import toast from "react-hot-toast";
import { useNavigate, useSearchParams } from "react-router-dom";
import { z } from "zod";

import {
  Badge, Button, Card, DatePicker, EmptyState, ErrorState, Input,
  PageHeader, Skeleton, Table, TBody, TD, TH, THead, TR,
} from "@/components/ui";
import { FirstRentMonthField } from "@/features/tenants/FirstRentMonthField";
import { optionalEmail } from "@/features/tenants/email";
import { firstRentMonthForApi } from "@/features/tenants/firstRentMonth";
import { EmailStatementsModal, Field, inputCls, KYC_TONE, RemindModal } from "@/features/tenants/shared";
import { useAuth } from "@/hooks/useAuth";
import { useBuildings } from "@/hooks/useBuildings";
import { useOpenFromLink } from "@/hooks/useOpenFromLink";
import { useCreateTenant, useTenants } from "@/hooks/useTenants";
import { useUnits } from "@/hooks/useUnits";
import { CAP, can } from "@/lib/access";
import { getErrorMessage } from "@/lib/apiError";
import { cn } from "@/lib/cn";
import { toDayFirst, todayIso } from "@/lib/dates";
import { downloadCsv } from "@/lib/downloadPdf";
import { isNonNegativeAmountOrBlank, isPositiveAmount } from "@/lib/formValidators";
import { avatarFor } from "@/lib/images";
import { formatBalance } from "@/lib/money";
import type { TenantListItem, UnitClassification } from "@/lib/types";

// ─── Create Tenant Form ──────────────────────────────────────────────────────
// The deposit is not a note on the tenant record: a non-zero figure is booked
// as a DEPOSIT payment (DR 1030 / CR 2100), so the three fields beside it
// describe the money actually received — how, when, and under what reference —
// the same three the payments screen asks for.
const createSchema = z
  .object({
    first_name: z.string().min(1, "Required"),
    last_name: z.string().min(1, "Required"),
    id_number: z.string().min(1, "Required"),
    kra_pin: z.string().regex(/^[AP]\d{9}[A-Z]$/, "Format: A007523148T").or(z.literal("")).optional(),
    phone: z.string().min(1, "Required"),
    email: optionalEmail,
    emergency_contact: z.string().optional(),
    emergency_phone: z.string().optional(),
    unit: z.coerce.number().min(1, "Select a unit"),
    monthly_rent: z
      .string()
      .min(1, "Required")
      .refine(isNonNegativeAmountOrBlank, "Enter a valid amount"),
    deposit_paid: z
      .string()
      .optional()
      .refine(isNonNegativeAmountOrBlank, "Enter a valid amount"),
    // "reconciliation": coming by bank / M-Pesa on the Co-op feed, so only the
    // agreed figure is recorded and the credit is split when it is assigned.
    deposit_arrives: z.enum(["now", "reconciliation"]),
    deposit_source: z.enum(["cash", "mpesa", "bank", "cheque"]).optional(),
    deposit_date: z.string().optional(),
    deposit_reference: z.string().optional(),
    // Kept as the string the input actually yields, and converted on submit.
    // It was `z.coerce.number()`, which turns an empty box into 0 and then
    // failed its own `.min(1)` — so a field marked optional blocked the entire
    // registration, reporting the error against Rent Due Day rather than
    // against anything that had been typed. Blank means "use the portfolio
    // default" (the 5th), which the API applies when the field is absent.
    due_day: z
      .string()
      .optional()
      .refine(
        (v) => !v || (/^\d+$/.test(v) && Number(v) >= 1 && Number(v) <= 31),
        "Between 1 and 31",
      ),
    move_in_date: z.string().min(1, "Required"),
    first_rent_month: z.string().optional(),
    is_billable: z.boolean().optional(),
    notes: z.string().optional(),
  })
  .superRefine((values, ctx) => {
    // Zero rent is only meaningful for an occupancy that is not charged — a
    // caretaker housed as part of their job. For a letting it is a typo that
    // would otherwise bill nothing, silently, every month.
    if (values.is_billable !== false && !isPositiveAmount(values.monthly_rent)) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["monthly_rent"],
        message: "Enter an amount greater than 0, or untick 'charge rent'",
      });
    }
    if (values.deposit_arrives === "reconciliation" && !isPositiveAmount(values.deposit_paid ?? "")) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["deposit_paid"],
        message: "Enter the deposit agreed, so Reconciliation knows how much of the payment is deposit",
      });
    }
    // A deposit is usually paid before the keys are handed over, so only a
    // future date is wrong.
    if (values.deposit_arrives === "now" && values.deposit_date && values.deposit_date > todayIso()) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["deposit_date"],
        message: "Cannot be in the future",
      });
    }
    if (values.first_rent_month && values.move_in_date
      && values.first_rent_month < values.move_in_date.slice(0, 7)) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["first_rent_month"],
        message: "Cannot be before the move-in month",
      });
    }
  });
type CreateFormValues = z.infer<typeof createSchema>;

/** What the deposit should be: one month's rent, three for a commercial unit.
 *  Mirrors apps/tenants/deposits.py — the rule lives there; this only previews
 *  it while the form is being filled in, and never overwrites what is typed. */
function expectedDeposit(rent: string, classification?: UnitClassification): number | null {
  const amount = Number(rent);
  if (!Number.isFinite(amount) || amount <= 0) return null;
  return amount * (classification === "BUSINESS" ? 3 : 1);
}

export function CreateTenantForm({ onClose }: { onClose: () => void }) {
  const { data: vacantUnits } = useUnits({ status: "vacant" });
  const createTenant = useCreateTenant();
  const {
    register, handleSubmit, watch, setValue, formState: { errors },
  } = useForm<CreateFormValues>({
    resolver: zodResolver(createSchema),
    defaultValues: {
      deposit_paid: "0",
      deposit_arrives: "now",
      deposit_source: "cash",
      is_billable: true,
      move_in_date: todayIso(),
    },
  });

  const [unitId, rent, deposit, isBillable, moveIn, firstRentMonth, arrives, source] = watch([
    "unit", "monthly_rent", "deposit_paid", "is_billable", "move_in_date", "first_rent_month",
    "deposit_arrives", "deposit_source",
  ]);
  const selectedUnit = vacantUnits?.find((u) => u.id === Number(unitId));
  const expected = expectedDeposit(rent ?? "", selectedUnit?.classification);
  const depositAmount = Number(deposit ?? 0);
  const viaReconciliation = arrives === "reconciliation";
  const booksMoney = !viaReconciliation && Number.isFinite(depositAmount) && depositAmount > 0;

  const onSubmit = async (values: CreateFormValues) => {
    const { due_day, first_rent_month, deposit_arrives, ...rest } = values;
    const payload: Record<string, unknown> = { ...rest };
    if (deposit_arrives === "reconciliation") {
      // Nothing is received yet, so there is no how / when / reference to send.
      payload.deposit_via_reconciliation = true;
      delete payload.deposit_source;
      delete payload.deposit_date;
      delete payload.deposit_reference;
    }
    // Omitted entirely when blank, so the API applies its own default rather
    // than being handed an empty string or a zero.
    if (due_day) payload.due_day = Number(due_day);
    if (first_rent_month) payload.first_rent_month = firstRentMonthForApi(first_rent_month);
    try {
      await createTenant.mutateAsync(payload);
      toast.success("Tenant registered");
      onClose();
    } catch (e) { toast.error(getErrorMessage(e, "Failed to register tenant")); }
  };
  return (
    <form onSubmit={handleSubmit(onSubmit)} className="space-y-5">
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        <Field label="First name *" error={errors.first_name?.message}>
          <input {...register("first_name")} className={inputCls} />
        </Field>
        <Field label="Last name *" error={errors.last_name?.message}>
          <input {...register("last_name")} className={inputCls} />
        </Field>
        <Field label="ID number *" error={errors.id_number?.message}>
          <input {...register("id_number")} className={inputCls} />
        </Field>
        <Field label="KRA PIN" error={errors.kra_pin?.message}>
          <input {...register("kra_pin")} className={inputCls} placeholder="A007523148T" />
        </Field>
        <Field label="Phone *" error={errors.phone?.message}>
          <input {...register("phone")} className={inputCls} placeholder="+254…" />
        </Field>
        <Field label="Email" error={errors.email?.message}>
          <input type="email" {...register("email")} className={inputCls} />
        </Field>
        <Field label="Unit *" error={errors.unit?.message}>
          <select {...register("unit")} className={inputCls}>
            <option value={0}>Select a vacant unit…</option>
            {vacantUnits?.map((u) => (
              <option key={u.id} value={u.id}>
                {u.building_name} — {u.label} (KES {Number(u.monthly_rent).toLocaleString()})
              </option>
            ))}
          </select>
        </Field>
        <Field label="Monthly rent (KES) *" error={errors.monthly_rent?.message}>
          <input {...register("monthly_rent")} className={inputCls} />
        </Field>
        <Field
          label="Rent Due Day (1-31)"
          error={errors.due_day?.message}
          hint="Leave blank for the 5th."
        >
          <input type="number" min={1} max={31} {...register("due_day")} className={inputCls} />
        </Field>

        <DatePicker label="Move-in date *" {...register("move_in_date")} error={errors.move_in_date?.message} />
        <FirstRentMonthField
          registration={register("first_rent_month")}
          moveIn={moveIn}
          value={firstRentMonth}
          error={errors.first_rent_month?.message}
          onUse={(month) => setValue("first_rent_month", month, { shouldValidate: true })}
        />
        <Field label="Emergency contact">
          <input {...register("emergency_contact")} className={inputCls} />
        </Field>
        <Field label="Emergency phone">
          <input {...register("emergency_phone")} className={inputCls} />
        </Field>
      </div>

      <fieldset className="rounded-lg hairline p-4">
        <legend className="px-1.5 text-sm font-medium text-ink-900">Rent security deposit</legend>
        <p className="mb-4 text-[11px] text-ink-500">
          Recorded against the deposits the landlord holds (a liability), not as
          rental income. Leave at 0 if no deposit was taken.
        </p>
        <div className="mb-4 space-y-2 text-sm" role="radiogroup" aria-label="How the deposit is paid">
          <label className="flex items-start gap-2.5">
            <input type="radio" value="now" {...register("deposit_arrives")} className="mt-1 accent-sage-600" />
            <span>
              <span className="font-medium text-ink-900">Received now — usually cash or cheque</span>
              <span className="block text-[11px] text-ink-500">Booked as the tenant&apos;s deposit straight away.</span>
            </span>
          </label>
          <label className="flex items-start gap-2.5">
            <input type="radio" value="reconciliation" {...register("deposit_arrives")} className="mt-1 accent-sage-600" />
            <span>
              <span className="font-medium text-ink-900">Paid by bank or M-Pesa — assign it in Reconciliation</span>
              <span className="block text-[11px] text-ink-500">
                Nothing is booked now. When the payment shows up in Reconciliation, assign it to this
                tenant: the deposit part is filled in for you and the rest goes to rent.
              </span>
            </span>
          </label>
        </div>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <div>
            <Field
              label={viaReconciliation ? "Deposit agreed (KES)" : "Deposit received (KES)"}
              error={errors.deposit_paid?.message}
            >
              <input {...register("deposit_paid")} className={inputCls} inputMode="decimal" />
            </Field>
            {expected !== null && (
              <p className="mt-1.5 text-[11px] text-ink-500">
                Expected KES {expected.toLocaleString()} (
                {selectedUnit?.classification === "BUSINESS" ? "3 months" : "1 month"}
                {"’"}s rent){" · "}
                <button
                  type="button"
                  className="underline underline-offset-2 hover:text-ink-900"
                  onClick={() => setValue("deposit_paid", String(expected), {
                    shouldValidate: true,
                  })}
                >
                  use this
                </button>
              </p>
            )}
          </div>
          <Field label="How it was received">
            <select {...register("deposit_source")} className={inputCls} disabled={!booksMoney}>
              <option value="cash">Cash</option>
              <option value="mpesa">M-Pesa</option>
              <option value="bank">Bank Transfer</option>
              <option value="cheque">Cheque</option>
            </select>
          </Field>
          <DatePicker
            label="Date received"
            {...register("deposit_date")}
            error={errors.deposit_date?.message}
            disabled={!booksMoney}
          />
          <Field label="Reference">
            <input
              {...register("deposit_reference")}
              className={inputCls}
              disabled={!booksMoney}
              placeholder="M-Pesa code / receipt no."
            />
          </Field>
        </div>
        {booksMoney && (source === "mpesa" || source === "bank") && (
          <p className="mt-3 rounded-md bg-warning-soft px-3 py-2.5 text-xs text-warning">
            Money paid to the paybill or the bank account also arrives in Reconciliation. If that is
            how it was paid, choose &ldquo;Paid by bank or M-Pesa&rdquo; above, or it will be booked twice.
          </p>
        )}
      </fieldset>

      <label className="flex items-start gap-2.5 text-sm">
        <input
          type="checkbox"
          {...register("is_billable")}
          className="mt-0.5 h-4 w-4 rounded border-border accent-sage-600"
        />
        <span>
          <span className="font-medium text-ink-900">Charge rent for this tenancy</span>
          <span className="mt-0.5 block text-[11px] text-ink-500">
            {isBillable === false
              ? "Not charged rent — excluded from the monthly rent run, rent and arrears reminders, and monthly statements. Use for a caretaker housed as part of their job."
              : "Leave ticked for an ordinary letting. Untick only for an occupancy that is not charged rent, such as a caretaker housed as part of their job."}
          </span>
        </span>
      </label>

      <div className="flex justify-end gap-2">
        <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
        <Button type="submit" loading={createTenant.isPending}>
          <Plus className="h-4 w-4" /> Register &amp; move in
        </Button>
      </div>
    </form>
  );
}

// ─── Filter dropdown ─────────────────────────────────────────────────────────
function FilterSelect({
  label, value, onChange, options,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: { value: string; label: string }[];
}) {
  return (
    <div className="relative">
      <select
        aria-label={label}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className={cn(
          "h-full w-full appearance-none rounded-md border border-border bg-surface py-2.5 pl-3.5 pr-9 text-sm transition-colors",
          "focus:border-teal-600 focus:outline-none focus:ring-2 focus:ring-ring/25",
          value ? "font-medium text-content" : "text-content-muted",
        )}
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>{o.label}</option>
        ))}
      </select>
      <ChevronDown className="pointer-events-none absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2 text-content-muted" />
    </div>
  );
}

// ─── Main Page ───────────────────────────────────────────────────────────────
export default function TenantsPage() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  // A caretaker sees the roster for their buildings, not what anyone owes:
  // the API leaves the balances off, so the columns and tools for them go too.
  const { user } = useAuth();
  const seesMoney = can(user, CAP.VIEW_FINANCE);
  const canMessage = can(user, CAP.SEND_MESSAGES);
  const canRegister = can(user, CAP.MANAGE_PROPERTY);
  const [statusFilter, setStatusFilter] = useState("");
  const [kycFilter, setKycFilter] = useState("");
  const [buildingFilter, setBuildingFilter] = useState<number | "">("");
  // Seed the paid/arrears filter from the URL so the dashboard's Arrears tile
  // drills straight into the in-arrears list.
  const [payFilter, setPayFilter] = useState(searchParams.get("payment_status") ?? "");
  const [search, setSearch] = useState(searchParams.get("q") ?? "");
  const [showForm, setShowForm] = useState(false);
  useOpenFromLink(() => setShowForm(true));
  const [remindTenant, setRemindTenant] = useState<TenantListItem | null>(null);
  const [exporting, setExporting] = useState(false);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [confirmingSend, setConfirmingSend] = useState(false);

  useEffect(() => { setSearch(searchParams.get("q") ?? ""); }, [searchParams]);
  useEffect(() => { setPayFilter(searchParams.get("payment_status") ?? ""); }, [searchParams]);

  const filters: Record<string, string | number> = {};
  if (statusFilter) filters.status = statusFilter;
  if (kycFilter) filters.kyc_status = kycFilter;
  if (buildingFilter) filters.building = buildingFilter;
  if (payFilter) filters.payment_status = payFilter;
  if (search) filters.search = search;

  async function handleExport() {
    setExporting(true);
    try {
      await downloadCsv("/tenants/export/", "tenants.csv", filters);
    } catch {
      toast.error("Could not export the tenant list.");
    } finally {
      setExporting(false);
    }
  }

  const { data: tenants, isLoading, isError, refetch } = useTenants(filters);
  const { data: buildings } = useBuildings();

  // Only tenants with an address can be sent to. Most of the roster has no email
  // on file yet, so the row is shown but its tick box is disabled and says why,
  // rather than letting the office select a send that can only fail.
  const emailable = useMemo(
    () => (tenants ?? []).filter((t) => Boolean(t.email)),
    [tenants],
  );
  // Select-all covers CURRENT tenants only. A former tenant can still be ticked
  // by hand — they may owe money and a statement is fair — but a filter that
  // includes moved-out records must not send them all a rent statement because
  // someone swept the whole list.
  const sweepable = useMemo(
    () => emailable.filter((t) => t.status === "active" || t.status === "notice_given"),
    [emailable],
  );
  const selectedTenants = useMemo(
    () => emailable.filter((t) => selectedIds.includes(t.id)),
    [emailable, selectedIds],
  );
  const allSweepableSelected =
    sweepable.length > 0 && sweepable.every((t) => selectedIds.includes(t.id));

  // A selection is only meaningful against the rows on screen: keeping ids after
  // a filter change would send to tenants the office can no longer see.
  useEffect(() => {
    setSelectedIds([]);
  }, [statusFilter, kycFilter, buildingFilter, payFilter, search]);

  const toggleTenant = (id: number) =>
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((i) => i !== id) : [...prev, id],
    );
  const toggleAll = () =>
    setSelectedIds(allSweepableSelected ? [] : sweepable.map((t) => t.id));

  const NO_EMAIL_HINT = "No email address on file — add one on the tenant page";

  // Build building filter tabs from actual buildings
  const buildingTabs = useMemo(() => [
    { id: "" as "" | number, name: "All buildings" },
    ...(buildings ?? []).map((b) => ({ id: b.id as "" | number, name: b.name })),
  ], [buildings]);

  const STATUSES = [
    { value: "", label: "All statuses" },
    { value: "active", label: "Active" },
    { value: "notice_given", label: "Notice Given" },
    { value: "moved_out", label: "Moved Out" },
  ];

  const PAY_FILTERS = [
    { value: "", label: "All payments" },
    { value: "paid", label: "Paid" },
    { value: "in_arrears", label: "In Arrears" },
  ];

  const KYC_FILTERS = [
    { value: "", label: "All KYC" },
    { value: "not_started", label: "Not Started" },
    { value: "pending", label: "Pending Review" },
    { value: "verified", label: "Verified" },
    { value: "rejected", label: "Rejected" },
  ];

  const pendingKycCount = tenants?.filter((t) => t.kyc_status === "pending").length ?? 0;

  const activeCount = tenants?.filter((t) => t.status === "active").length ?? 0;

  const openTenant = (id: number) => navigate(`/tenants/${id}`);

  return (
    <>
      <div className="space-y-6">
        <PageHeader
          eyebrow="People"
          title="Tenants"
          description={`${activeCount} active · ${tenants?.length ?? 0} total on file${pendingKycCount > 0 ? ` · ${pendingKycCount} pending KYC` : ""}.`}
          actions={
            <div className="flex items-center gap-2">
              {seesMoney && (
                <Button
                  variant="glass"
                  onClick={handleExport}
                  disabled={exporting || !tenants?.length}
                >
                  <Download className="h-4 w-4" />
                  {exporting ? "Exporting…" : "Export CSV"}
                </Button>
              )}
              {canRegister && (
                <Button onClick={() => setShowForm(!showForm)}>
                  {showForm ? <X className="h-4 w-4" /> : <UserPlus className="h-4 w-4" />}
                  {showForm ? "Cancel" : "Register Tenant"}
                </Button>
              )}
            </div>
          }
        />

        {showForm && canRegister && (
          <Card variant="glass" padding="md" className="animate-fade-up">
            <p className="mb-4 font-display text-lg font-semibold text-ink-900">New tenant</p>
            <CreateTenantForm onClose={() => setShowForm(false)} />
          </Card>
        )}

        {/* Search + filters */}
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center">
          <Input
            className="lg:flex-1"
            leftIcon={<Search className="h-4 w-4" />}
            placeholder="Search by name, ID, phone…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          {/* Two across until lg: four columns of a tablet-width row leaves each
              select ~130px, which clips its own label ("All building⋯"). */}
          <div className="grid grid-cols-2 gap-2 lg:flex lg:flex-wrap">
            <FilterSelect
              label="Filter by building"
              value={String(buildingFilter)}
              onChange={(v) => setBuildingFilter(v === "" ? "" : Number(v))}
              options={buildingTabs.map((b) => ({ value: String(b.id), label: b.name }))}
            />
            <FilterSelect
              label="Filter by status"
              value={statusFilter}
              onChange={setStatusFilter}
              options={STATUSES}
            />
            {seesMoney && (
              <FilterSelect
                label="Filter by payment status"
                value={payFilter}
                onChange={setPayFilter}
                options={PAY_FILTERS}
              />
            )}
            <FilterSelect
              label="Filter by KYC status"
              value={kycFilter}
              onChange={setKycFilter}
              options={KYC_FILTERS.map((s) => ({
                value: s.value,
                label: s.value === "pending" && pendingKycCount > 0
                  ? `${s.label} (${pendingKycCount})`
                  : s.label,
              }))}
            />
          </div>
        </div>

        {selectedIds.length > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-sage-500/10 px-4 py-3">
            <p className="text-sm font-medium text-ink-900 dark:text-white">
              {selectedIds.length} tenant{selectedIds.length === 1 ? "" : "s"} selected
              <span className="ml-2 font-normal text-ink-500">
                Each will be emailed their rent statement as a PDF.
              </span>
            </p>
            <div className="flex items-center gap-2">
              <Button variant="glass" size="sm" onClick={() => setSelectedIds([])}>
                Clear
              </Button>
              <Button size="sm" onClick={() => setConfirmingSend(true)}>
                <Mail className="h-4 w-4" /> Email statements
              </Button>
            </div>
          </div>
        )}

        {isLoading ? (
          <div className="space-y-2">{Array.from({length:5}).map((_,i) => <Skeleton key={i} className="h-14" />)}</div>
        ) : isError ? (
          <ErrorState
            title="Tenants could not be loaded."
            description="The tenant list did not come back. This is usually temporary."
            onRetry={() => void refetch()}
          />
        ) : !tenants?.length ? (
          <EmptyState icon={<UserPlus className="h-5 w-5" />} title="No tenants found" description="Try a different filter or register your first tenant." />
        ) : (
          <>
            {/* Desktop table */}
            <div className="hidden md:block">
              <Table minWidth={1180}>
                <THead>
                  <TR>
                    {canMessage && (
                    <TH className="w-10">
                      <input
                        type="checkbox"
                        checked={allSweepableSelected}
                        onChange={toggleAll}
                        disabled={sweepable.length === 0}
                        aria-label="Select all current tenants with an email address"
                        title={sweepable.length === 0
                          ? "No current tenant in this list has an email address on file"
                          : `Select all ${sweepable.length} current tenants with an email address`}
                        className="h-4 w-4 accent-sage-500"
                      />
                    </TH>
                    )}
                    <TH>Tenant</TH>
                    <TH>Building</TH>
                    <TH>Unit</TH>
                    <TH>Phone</TH>
                    <TH className="text-right">Rent (KES)</TH>
                    {seesMoney && <TH className="text-right">Balance (KES)</TH>}
                    <TH>Move-in</TH>
                    <TH>Status</TH>
                    <TH>KYC</TH>
                    <TH className="text-right">Actions</TH>
                  </TR>
                </THead>
                <TBody>
                  {tenants.map((t) => (
                    <TR
                      key={t.id}
                      className="cursor-pointer hover:bg-ink-50/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ochre-500/40 dark:hover:bg-ink-800/30"
                      role="button"
                      tabIndex={0}
                      aria-label={`View ${t.full_name}`}
                      onClick={() => openTenant(t.id)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          openTenant(t.id);
                        }
                      }}
                    >
                      {canMessage && (
                      <TD onClick={(e) => e.stopPropagation()}>
                        <input
                          type="checkbox"
                          checked={selectedIds.includes(t.id)}
                          onChange={() => toggleTenant(t.id)}
                          disabled={!t.email}
                          aria-label={`Select ${t.full_name} for a statement email`}
                          title={t.email ? `Email statement to ${t.email}` : NO_EMAIL_HINT}
                          className="h-4 w-4 accent-sage-500 disabled:cursor-not-allowed disabled:opacity-40"
                        />
                      </TD>
                      )}
                      <TD>
                        {/* w-max: a flex box reports a smaller min-content width
                            than its items need, so the column is sized too
                            narrow and the name spills into Building. */}
                        <div className="flex w-max items-center gap-3">
                          <img src={avatarFor(t.full_name)} alt="" aria-hidden className="h-9 w-9 shrink-0 rounded-full" />
                          <p className="font-medium text-ink-900">{t.full_name}</p>
                        </div>
                      </TD>
                      {/* Building names run long ("… Business Arcade - Matasia
                          Commercial & Residential Properties"); cap the column
                          and keep the full name in the title. */}
                      <TD className="max-w-[220px] truncate text-ink-500" title={t.building_name}>
                        {t.building_name}
                      </TD>
                      <TD>{t.unit_label}</TD>
                      <TD className="font-mono text-xs">{t.phone}</TD>
                      <TD className="text-right font-medium tabular-nums">{Number(t.monthly_rent).toLocaleString()}</TD>
                      {seesMoney && (
                        <TD className="text-right tabular-nums">
                          <span className={cn("font-medium", Number(t.balance) > 0 ? "text-coral-600" : "text-sage-600")}>
                            {formatBalance(t.balance)}
                          </span>
                        </TD>
                      )}
                      <TD className="text-ink-500">{toDayFirst(t.move_in_date)}</TD>
                      <TD>
                        {/* Siblings in the cell's own inline flow, deliberately
                            not wrapped in a flex container: a wrapper changed
                            the row height for EVERY tenant and tripped the
                            responsive E2E gate, which holds a row to one line
                            of text plus padding. A billable tenant's markup is
                            what it always was. */}
                        <Badge tone={t.status === "active" ? "sage" : t.status === "notice_given" ? "ochre" : "neutral"} withDot>
                          {t.status_display}
                        </Badge>
                        {/* Without this the row just looks like a tenant who
                            never owes anything and is never reminded. */}
                        {t.is_billable === false && (
                          <Badge tone="neutral" className="ml-1" title="Not charged rent — excluded from billing, reminders and statements">
                            Rent-free
                          </Badge>
                        )}
                      </TD>
                      <TD>
                        <Badge tone={KYC_TONE[t.kyc_status]} withDot>{t.kyc_status_display}</Badge>
                      </TD>
                      <TD className="text-right">
                        {canMessage && t.payment_status === "in_arrears" && t.status !== "moved_out" ? (
                          <Button
                            size="sm"
                            variant="glass"
                            aria-label={`Send rent reminder to ${t.full_name}`}
                            onClick={(e) => {
                              e.stopPropagation();
                              setRemindTenant(t);
                            }}
                          >
                            <BellRing className="h-3.5 w-3.5" /> Remind
                          </Button>
                        ) : (
                          <span className="text-ink-300">—</span>
                        )}
                      </TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            </div>
            {/* Mobile cards */}
            <div className="grid gap-3 md:hidden">
              {tenants.map((t) => (
                <Card
                  key={t.id}
                  variant="glass"
                  padding="sm"
                  className="min-w-0 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ochre-500/40"
                  role="button"
                  tabIndex={0}
                  aria-label={`View ${t.full_name}`}
                  onClick={() => openTenant(t.id)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      openTenant(t.id);
                    }
                  }}
                >
                  <div className="flex items-start gap-3">
                    {canMessage && (
                      <input
                        type="checkbox"
                        checked={selectedIds.includes(t.id)}
                        onClick={(e) => e.stopPropagation()}
                        onChange={() => toggleTenant(t.id)}
                        disabled={!t.email}
                        aria-label={`Select ${t.full_name} for a statement email`}
                        title={t.email ? `Email statement to ${t.email}` : NO_EMAIL_HINT}
                        className="mt-1 h-4 w-4 shrink-0 accent-sage-500 disabled:cursor-not-allowed disabled:opacity-40"
                      />
                    )}
                    <img src={avatarFor(t.full_name)} alt="" aria-hidden className="h-10 w-10 rounded-full" />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <p className="truncate font-medium text-ink-900">{t.full_name}</p>
                          <p className="truncate text-[11px] text-ink-500">{t.building_name} · {t.unit_label}</p>
                        </div>
                        <div className="flex flex-col items-end gap-1">
                          <Badge tone={t.status === "active" ? "sage" : t.status === "notice_given" ? "ochre" : "neutral"} withDot>{t.status_display}</Badge>
                          {t.is_billable === false && <Badge tone="neutral">Rent-free</Badge>}
                          <Badge tone={KYC_TONE[t.kyc_status]} withDot>{t.kyc_status_display}</Badge>
                        </div>
                      </div>
                      <div className="mt-2 flex items-center justify-between text-xs">
                        <a href={`tel:${t.phone}`} onClick={(e) => e.stopPropagation()} className="flex items-center gap-1 text-sage-600">
                          <Phone className="h-3 w-3" />{t.phone}
                        </a>
                        {seesMoney && (
                          <p className={cn("font-medium tabular-nums", t.payment_status === "in_arrears" ? "text-coral-600" : "text-ink-900")}>
                            {t.payment_status === "in_arrears"
                              ? `KES ${formatBalance(t.balance)} due`
                              : Number(t.balance) < 0
                                ? `KES ${formatBalance(t.balance)}`
                                : "Paid up"}
                          </p>
                        )}
                      </div>
                      {canMessage && t.payment_status === "in_arrears" && t.status !== "moved_out" && (
                        <div className="mt-2 flex justify-end">
                          <Button
                            size="sm"
                            variant="glass"
                            aria-label={`Send rent reminder to ${t.full_name}`}
                            onClick={(e) => {
                              e.stopPropagation();
                              setRemindTenant(t);
                            }}
                          >
                            <BellRing className="h-3.5 w-3.5" /> Remind
                          </Button>
                        </div>
                      )}
                    </div>
                  </div>
                </Card>
              ))}
            </div>
          </>
        )}
      </div>

      {remindTenant && (
        <RemindModal tenant={remindTenant} onClose={() => setRemindTenant(null)} />
      )}

      {confirmingSend && selectedTenants.length > 0 && (
        <EmailStatementsModal
          tenants={selectedTenants}
          onClose={() => setConfirmingSend(false)}
          onSent={() => setSelectedIds([])}
        />
      )}
    </>
  );
}
