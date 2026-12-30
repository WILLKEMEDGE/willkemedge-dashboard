/**
 * TenantDetailPage — /tenants/:id
 *
 * The bottom of the Property → Unit → Tenant drill-down, and (since we replaced
 * the tenant modal) the single place to manage a tenant: contact info, payment
 * history + arrears, the downloadable statement, KYC, edit / notice / move-out,
 * and a rent reminder (SMS / Email).
 */
import { zodResolver } from "@hookform/resolvers/zod";
import { AlertTriangle, ArrowLeft, BellRing, Download, History, LogIn, LogOut, Mail, Pencil, Phone, Plus, Send, Undo2 } from "lucide-react";
import { useEffect, useState } from "react";
import { useForm } from "react-hook-form";
import toast from "react-hot-toast";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { z } from "zod";

import {
  Badge, Button, Card, DatePicker, ErrorState, Skeleton,
  Table, TBody, TD, TH, THead, TR,
} from "@/components/ui";
import { CreditsPanel } from "@/features/credits/CreditsPanel";
import { DepositSettlementLinks } from "@/features/credits/DepositSettlement";
import { VoidPaymentModal } from "@/features/payments/VoidPaymentModal";
import { MoveInAgainForm } from "@/features/tenants/MoveInAgainForm";
import { optionalEmail } from "@/features/tenants/email";
import { FirstRentMonthField } from "@/features/tenants/FirstRentMonthField";
import { firstRentMonthForApi, firstRentMonthFromApi } from "@/features/tenants/firstRentMonth";
import { SpacePanel } from "@/features/tenants/SpacePanel";
import { Field, KycPanel, RemindModal, inputCls } from "@/features/tenants/shared";
import { useAuth } from "@/hooks/useAuth";
import { useCreditPosition } from "@/hooks/useCredits";
import type { Payment } from "@/hooks/usePayments";
import {
  useEmailStatement, usePaymentHistory, useMoveOutNotice, useMoveOutTenant, useTenant,
  useUpdateTenant,
} from "@/hooks/useTenants";
import { getErrorMessage } from "@/lib/apiError";
import { cn } from "@/lib/cn";
import { toDayFirst, todayIso } from "@/lib/dates";
import { downloadPdf } from "@/lib/downloadPdf";
import { isNonNegativeAmountOrBlank, isPositiveAmount } from "@/lib/formValidators";
import { formatBalanceKES, formatKES } from "@/lib/money";
import {
  DEFAULT_RENT_ROLL_FILTER, RENT_ROLL_PRESETS, filterByMonth, filterRentRoll, monthOfIsoDate,
  parseRentRollFilter, rowMonthValue,
} from "@/lib/rentRollFilter";

const KES = formatKES;

// ─── Edit / Notice / Move-out schemas ────────────────────────────────────────
const editSchema = z.object({
  first_name: z.string().min(1, "Required"),
  last_name: z.string().min(1, "Required"),
  id_number: z.string().trim().min(1, "Required"),
  kra_pin: z.string().regex(/^[AP]\d{9}[A-Z]$/, "Format: A007523148T").or(z.literal("")).optional(),
  phone: z.string().min(1, "Required"),
  email: optionalEmail,
  care_of: z.string().optional(),
  monthly_rent: z.string().min(1, "Required").refine(isNonNegativeAmountOrBlank, "Enter a valid amount"),
  deposit_paid: z.string().optional().refine(isNonNegativeAmountOrBlank, "Enter a valid amount"),
  agreed_deposit: z.string().optional().refine(isNonNegativeAmountOrBlank, "Enter a valid amount"),
  due_day: z.coerce.number().int().min(1).max(31).optional(),
  emergency_contact: z.string().optional(),
  emergency_phone: z.string().optional(),
  is_billable: z.boolean().optional(),
  billing_frequency: z.enum(["monthly", "quarterly"]).optional(),
  vat_exempt: z.boolean().optional(),
  first_rent_month: z.string().optional(),
  notes: z.string().optional(),
}).superRefine((values, ctx) => {
  // Zero rent only means something for an occupancy that is not charged — a
  // caretaker housed as part of their job. On a letting it is a typo that
  // would bill nothing, silently, every month.
  if (values.is_billable !== false && !isPositiveAmount(values.monthly_rent)) {
    ctx.addIssue({
      code: z.ZodIssueCode.custom,
      path: ["monthly_rent"],
      message: "Enter an amount greater than 0, or untick 'charge rent'",
    });
  }
});
type EditFormValues = z.infer<typeof editSchema>;

const noticeSchema = z.object({
  notice_date: z.string().min(1, "Required"),
  intended_move_out_date: z.string().min(1, "Required"),
  notes: z.string().optional(),
});
type NoticeFormValues = z.infer<typeof noticeSchema>;

const moveOutSchema = z.object({
  move_out_date: z.string().min(1, "Required"),
  notes: z.string().optional(),
});
type MoveOutFormValues = z.infer<typeof moveOutSchema>;

type Mode = "view" | "edit" | "notice" | "moveout" | "movein";

export default function TenantDetailPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { data: tenant, isLoading, isError, refetch } = useTenant(id ?? null);
  const { data: history } = usePaymentHistory(id ?? null);
  // Which months of the rent roll to show. Kept in the URL so a reload, the
  // back button or a shared link opens on the same view; the default (last
  // three months) is left out so a plain /tenants/:id link stays plain.
  const [searchParams, setSearchParams] = useSearchParams();
  const rollFilter = parseRentRollFilter(searchParams.get("roll"));
  const setRollFilter = (value: string) => {
    setSearchParams((params) => {
      if (value === DEFAULT_RENT_ROLL_FILTER) params.delete("roll");
      else params.set("roll", value);
      return params;
    }, { replace: true });
  };
  // Payment history takes the same filter, in its own `?pay=` param, applied to
  // the date the money arrived (not the rent period it was booked to).
  const payFilter = parseRentRollFilter(searchParams.get("pay"));
  const setPayFilter = (value: string) => {
    setSearchParams((params) => {
      if (value === DEFAULT_RENT_ROLL_FILTER) params.delete("pay");
      else params.set("pay", value);
      return params;
    }, { replace: true });
  };
  // Commercial units carry 16% VAT and the statement bills it as its own
  // column; residential is exempt. Drive it off the ledger rather than the
  // unit's classification so a unit reclassified mid-tenancy still shows the
  // VAT it was actually charged.
  const showVat = (history?.monthly_ledger ?? []).some((m) => Number(m.vat) > 0);
  const showCredits = (history?.monthly_ledger ?? []).some((m) => Number(m.credits ?? 0) > 0);
  const showRefunds = (history?.monthly_ledger ?? []).some((m) => Number(m.refunds ?? 0) > 0);
  // The arrears card shows the balance owed as at now — what the landlord
  // actually chases — rather than a sum across every period.
  //
  // It has to match on the month rather than take the last row: the ledger runs
  // PAST today whenever a tenant has paid ahead. Fortcom's quarterly transfer
  // put rows in September and October, so the last row there is October and the
  // card would have read three months of accrued VAT instead of this month's.
  const monthKey = (year: number, month: number) => year * 12 + (month - 1);
  const now = new Date();
  const nowKey = monthKey(now.getFullYear(), now.getMonth() + 1);
  const ledger = history?.monthly_ledger ?? [];
  const thisMonth =
    ledger.find((m) => monthKey(m.period_year, m.period_month) === nowKey)
    // A tenancy whose ledger stops short of today (moved out, say) falls back
    // to its most recent month rather than showing nothing.
    ?? [...ledger].reverse().find((m) => monthKey(m.period_year, m.period_month) <= nowKey)
    ?? null;
  const owedNow = Number(thisMonth?.balance ?? 0);
  // Filtering only hides rows: balances and the card above read the full roll.
  const rollRows = filterRentRoll(ledger, rollFilter);
  const allPayments = history?.payments ?? [];
  const paymentRows = filterByMonth(allPayments, payFilter, (p) => monthOfIsoDate(p.payment_date));
  // One option per month money arrived in, newest first (the list is newest first).
  const paymentMonths = [...new Set(allPayments.map((p) => p.payment_date.slice(0, 7)))].map((value) => ({
    value,
    label: new Date(`${value}-01T00:00:00`).toLocaleDateString("en-GB", { month: "short", year: "numeric" }),
  }));
  const paymentTotal = paymentRows
    .filter((p) => !p.is_void)
    .reduce((sum, p) => sum + Number(p.amount), 0);
  // Derived by the backend from one rule (apps/tenants/deposits.py) so the
  // page, the integrity check and the API cannot drift on what a deposit
  // should be. Older API responses omit them; fall back rather than render NaN.
  //
  // The card states the rule; it does not chase the gap. `deposit_shortfall` is
  // still served and `check_data_integrity` still reports on it — a deposit
  // below the rule is worth knowing — but a tenant page is not the place to
  // dun a figure the landlord may well have agreed to.
  const depositMonths = Number(tenant?.deposit_months ?? 1);
  // Matches PLACEHOLDER_ID_PREFIX in buildings/management/commands/seed_caretaker_units.py.
  const idIsPlaceholder = Boolean(tenant?.id_number?.startsWith("PENDING-"));
  // A deposit can be agreed at a figure the rule does not produce — say a
  // letting settled at 14,000 against a 15,000 rent. Where it has been, the
  // card must say so rather than quoting months of rent that were never the
  // basis of the agreement.
  const depositAgreed = tenant?.deposit_is_agreed ?? false;
  // "1 month's rent" but "3 months' rent" — the apostrophe moves.
  const depositRule = depositAgreed
    ? "agreed amount"
    : depositMonths === 1 ? "1 month's rent" : `${depositMonths} months' rent`;
  const updateTenant = useUpdateTenant(id ?? "");
  const moveOutNotice = useMoveOutNotice(id ?? "");
  const moveOut = useMoveOutTenant(id ?? "");

  const [mode, setMode] = useState<Mode>("view");
  const [reminding, setReminding] = useState(false);
  // Credits and refunds forgive or pay out money: owner-only, the same
  // privilege as waiving arrears or voiding a payment.
  const { user } = useAuth();
  const canManageCredit = Boolean(user?.can_forgive_money);
  // Voiding is owner-only on the API (CanForgiveMoney), same as credits.
  const [voidTarget, setVoidTarget] = useState<Payment | null>(null);
  const { data: creditPosition } = useCreditPosition(id ?? null);
  const refundable = Number(creditPosition?.refundable ?? 0);
  const creditsHeld = Number(creditPosition?.credits_held ?? 0);
  const refundsToSend = Number(creditPosition?.refunds_to_send ?? 0);
  const [downloading, setDownloading] = useState(false);
  const emailStatement = useEmailStatement();

  const editForm = useForm<EditFormValues>({ resolver: zodResolver(editSchema) });
  const noticeForm = useForm<NoticeFormValues>({
    resolver: zodResolver(noticeSchema),
    defaultValues: { notice_date: todayIso(), intended_move_out_date: "", notes: "" },
  });
  const moveOutForm = useForm<MoveOutFormValues>({
    resolver: zodResolver(moveOutSchema),
    defaultValues: { move_out_date: todayIso(), notes: "" },
  });

  useEffect(() => {
    if (tenant) {
      editForm.reset({
        first_name: tenant.first_name, last_name: tenant.last_name,
        id_number: tenant.id_number ?? "",
        kra_pin: tenant.kra_pin ?? "",
        phone: tenant.phone, email: tenant.email ?? "",
        care_of: tenant.care_of ?? "",
        monthly_rent: String(tenant.monthly_rent),
        deposit_paid: String(tenant.deposit_paid),
        agreed_deposit: tenant.agreed_deposit == null ? "" : String(tenant.agreed_deposit),
        emergency_contact: tenant.emergency_contact ?? "",
        emergency_phone: tenant.emergency_phone ?? "",
        due_day: tenant.due_day ?? 5,
        is_billable: tenant.is_billable ?? true,
        billing_frequency: tenant.billing_frequency ?? "monthly",
        vat_exempt: tenant.vat_exempt ?? false,
        first_rent_month: firstRentMonthFromApi(tenant.first_rent_month),
        notes: tenant.notes ?? "",
      });
    }
  }, [tenant, editForm]);

  async function handleEmailStatement() {
    if (!tenant?.email) {
      toast.error("This tenant has no email address on file. Add one under Edit.");
      return;
    }
    try {
      const res = await emailStatement.mutateAsync(tenant.id);
      if (res.sent > 0) {
        toast.success(`Statement emailed to ${tenant.email}`);
      } else {
        const err = res.notifications?.[0]?.error;
        toast.error(err ? `Could not send: ${err}` : "The statement could not be emailed.");
      }
    } catch (e) {
      toast.error(getErrorMessage(e, "Failed to email the statement."));
    }
  }

  async function handleStatement() {
    setDownloading(true);
    try {
      await downloadPdf(`/tenants/${id}/statement-pdf/`, `Statement-${tenant?.full_name ?? id}.pdf`);
    } catch (e) {
      toast.error(getErrorMessage(e, "Could not download the statement."));
    } finally {
      setDownloading(false);
    }
  }

  if (isLoading) {
    return <div className="space-y-4">{Array.from({ length: 4 }).map((_, i) => <Skeleton key={i} className="h-24" />)}</div>;
  }
  if (isError || !tenant) {
    return (
      <ErrorState
        title="Tenant could not be loaded."
        description="This is usually temporary."
        onRetry={() => void refetch()}
      />
    );
  }

  const isActive = tenant.status === "active" || tenant.status === "notice_given";
  const inArrears = tenant.payment_status === "in_arrears";
  const tenancies = tenant.tenancies ?? [];
  // Only a tenancy that has ended can be followed by another, and only while
  // the person does not already hold a current one elsewhere.
  const canMoveInAgain = tenant.status === "moved_out"
    && !tenancies.some((t) => t.status === "active" || t.status === "notice_given");

  // The void modal takes a full Payment; history rows carry only part of one.
  const voidPayment = (p: (typeof paymentRows)[number]) => setVoidTarget({
    id: p.id,
    tenant: tenant.id,
    tenant_name: tenant.full_name,
    unit_label: tenant.unit_label,
    building_name: tenant.building_name,
    amount: p.amount,
    payment_date: p.payment_date,
    period_month: p.period_month,
    period_year: p.period_year,
    source: p.source,
    source_display: p.source,
    payment_type: "",
    reference: p.reference,
    notes: "",
    is_void: false,
    voided_at: null,
    void_reason: "",
    created_at: "",
  });

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <button
            onClick={() => navigate(-1)}
            className="-mt-2 inline-flex min-h-9 items-center gap-1 text-sm text-content-muted hover:text-content"
          >
            <ArrowLeft className="h-4 w-4" /> Back
          </button>
          <h1 className="font-display text-2xl font-bold text-content sm:text-3xl">{tenant.full_name}</h1>
          <p className="mt-1 text-sm text-content-muted">
            {tenant.building_name} · {(tenant.space_units?.length ?? 1) > 1 ? `Units ${tenant.space_label}` : `Unit ${tenant.unit_label}`}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {isActive && mode === "view" && (
            <>
              {inArrears && (
                <Button variant="outline" onClick={() => setReminding(true)}>
                  <BellRing className="h-4 w-4" /> Remind
                </Button>
              )}
              <Button variant="outline" onClick={() => setMode("edit")}><Pencil className="h-4 w-4" /> Edit</Button>
              <Button variant="outline" onClick={handleStatement} loading={downloading}>
                <Download className="h-4 w-4" /> Statement PDF
              </Button>
              <Button
                variant="outline"
                onClick={handleEmailStatement}
                loading={emailStatement.isPending}
                disabled={!tenant.email}
                title={tenant.email
                  ? `Email the statement to ${tenant.email}`
                  : "No email address on file — add one under Edit"}
              >
                <Mail className="h-4 w-4" /> Email Statement
              </Button>
              {canManageCredit && (
                <>
                  <Button variant="outline" onClick={() => navigate(`/tenants/${id}/charges/new`)}>
                    <Plus className="h-4 w-4" /> Add Charge
                  </Button>
                  <Button variant="outline" onClick={() => navigate(`/tenants/${id}/credits/new`)}>
                    <Plus className="h-4 w-4" /> Add Credit
                  </Button>
                </>
              )}
              <Button variant="outline" onClick={() => setMode("notice")}><AlertTriangle className="h-4 w-4" /> Notice</Button>
              <Button variant="danger" onClick={() => setMode("moveout")}><LogOut className="h-4 w-4" /> Move Out</Button>
            </>
          )}
          {!isActive && mode === "view" && (
            <>
              {canMoveInAgain && (
                <Button onClick={() => setMode("movein")}><LogIn className="h-4 w-4" /> Move In Again</Button>
              )}
              {/* Damage found at handover is still recharged to a tenant who has left. */}
              {canManageCredit && tenant.status === "moved_out" && (
                <Button variant="outline" onClick={() => navigate(`/tenants/${id}/charges/new`)}>
                  <Plus className="h-4 w-4" /> Add Charge
                </Button>
              )}
              {/* A tenant who has left can still be owed money back. */}
              {canManageCredit && (
                <Button variant="outline" onClick={() => navigate(`/tenants/${id}/credits/new`)}>
                  <Plus className="h-4 w-4" /> Add Credit
                </Button>
              )}
              <Button variant="outline" onClick={handleStatement} loading={downloading}>
                <Download className="h-4 w-4" /> Statement PDF
              </Button>
            </>
          )}
          {mode !== "view" && (
            <Button variant="ghost" onClick={() => setMode("view")}>Cancel</Button>
          )}
        </div>
      </div>

      {/* Edit / Notice / Move-out forms */}
      {mode === "edit" && (
        <Card padding="md">
          <form onSubmit={editForm.handleSubmit(async (v) => {
            // An empty box means "back to the rule". Send null rather than ""
            // so the override is cleared instead of the field being ignored.
            const payload = {
              ...v,
              agreed_deposit: v.agreed_deposit?.trim() ? v.agreed_deposit : null,
              first_rent_month: firstRentMonthForApi(v.first_rent_month),
            };
            try { await updateTenant.mutateAsync(payload as unknown as Record<string, unknown>); toast.success("Updated"); setMode("view"); }
            catch (e) { toast.error(getErrorMessage(e, "Failed to update tenant")); }
          })} className="space-y-4">
            <p className="font-semibold text-content">Edit tenant details</p>
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              <Field label="First name" error={editForm.formState.errors.first_name?.message}><input {...editForm.register("first_name")} className={inputCls} /></Field>
              <Field label="Last name" error={editForm.formState.errors.last_name?.message}><input {...editForm.register("last_name")} className={inputCls} /></Field>
              {/* Editable because a tenancy can be recorded before the papers
                  are to hand — a seeded caretaker carries a PENDING- placeholder
                  until the real number is known. */}
              <Field
                label="ID number"
                error={editForm.formState.errors.id_number?.message}
                hint={idIsPlaceholder ? "Placeholder — replace with the real ID number." : undefined}
              >
                <input {...editForm.register("id_number")} className={inputCls} />
              </Field>
              <Field label="KRA PIN" error={editForm.formState.errors.kra_pin?.message}><input {...editForm.register("kra_pin")} className={inputCls} placeholder="A007523148T" /></Field>
              <Field label="Phone" error={editForm.formState.errors.phone?.message}><input {...editForm.register("phone")} className={inputCls} /></Field>
              <Field label="Email" error={editForm.formState.errors.email?.message}><input {...editForm.register("email")} className={inputCls} /></Field>
              <Field label="Monthly rent (KES)" error={editForm.formState.errors.monthly_rent?.message}><input {...editForm.register("monthly_rent")} className={inputCls} /></Field>
              {/* Changing this books the difference to 1030/2100, so the
                  statement and the balance sheet follow the edit. */}
              <Field
                label="Rent security deposit (KES)"
                error={editForm.formState.errors.deposit_paid?.message}
                hint="Changing this books the difference to the deposit account and shows on the statement."
              >
                <input {...editForm.register("deposit_paid")} className={inputCls} />
              </Field>
              {/* The override, not the default: blank leaves the letting on the
                  rule (one month's rent, three commercial). It exists because
                  some deposits were agreed at a figure the rule never produces,
                  and holding those against it reported a shortfall nobody owed. */}
              <Field
                label="Agreed deposit — overrides the rule (KES)"
                error={editForm.formState.errors.agreed_deposit?.message}
                hint={`Leave blank to expect ${depositMonths === 1 ? "1 month's" : `${depositMonths} months'`} rent.`}
              >
                <input {...editForm.register("agreed_deposit")} className={inputCls} placeholder="Blank = use the rule" />
              </Field>
              <Field label="Rent Due Day (1-31)" error={editForm.formState.errors.due_day?.message}><input type="number" min={1} max={31} {...editForm.register("due_day")} className={inputCls} /></Field>
              <Field
                label="Billed"
                hint="Quarterly raises a calendar quarter's rent together on the run before it starts. Each month is still its own charge."
              >
                <select {...editForm.register("billing_frequency")} className={inputCls}>
                  <option value="monthly">Monthly</option>
                  <option value="quarterly">Quarterly, in advance</option>
                </select>
              </Field>
              <FirstRentMonthField
                registration={editForm.register("first_rent_month")}
                moveIn={tenant.move_in_date}
                value={editForm.watch("first_rent_month")}
                error={editForm.formState.errors.first_rent_month?.message}
                onUse={(month) => editForm.setValue("first_rent_month", month, { shouldValidate: true })}
              />
              <Field label="Emergency contact"><input {...editForm.register("emergency_contact")} className={inputCls} /></Field>
              <Field label="Emergency phone"><input {...editForm.register("emergency_phone")} className={inputCls} /></Field>
              <Field label="c/o (appears on rent statement)"><input {...editForm.register("care_of")} className={inputCls} placeholder="e.g. David Chibeka" /></Field>
            </div>
            <label className="flex items-start gap-2.5 text-sm">
              <input
                type="checkbox"
                {...editForm.register("is_billable")}
                className="mt-0.5 h-4 w-4 rounded border-border accent-sage-600"
              />
              <span>
                <span className="font-medium text-content">Charge rent for this tenancy</span>
                <span className="mt-0.5 block text-[11px] text-ink-500">
                  Untick for an occupancy that is not charged rent, such as a caretaker
                  housed as part of their job. Excluded from the monthly rent run, the
                  rent and arrears reminders, and monthly statements.
                </span>
              </span>
            </label>
            {tenant.unit_classification === "BUSINESS" && (
              <label className="flex items-start gap-2.5 text-sm">
                <input
                  type="checkbox"
                  {...editForm.register("vat_exempt")}
                  className="mt-0.5 h-4 w-4 rounded border-border accent-sage-600"
                />
                <span>
                  <span className="font-medium text-content">No VAT on this letting</span>
                  <span className="mt-0.5 block text-[11px] text-ink-500">
                    Rent is charged without 16% VAT from the next charge raised. Charges
                    already raised keep their VAT until they are restated.
                  </span>
                </span>
              </label>
            )}
            <div className="flex justify-end gap-2">
              <Button type="button" variant="ghost" onClick={() => setMode("view")}>Cancel</Button>
              <Button type="submit" loading={updateTenant.isPending}>Save changes</Button>
            </div>
          </form>
        </Card>
      )}

      {mode === "notice" && (
        <Card padding="md">
          <form onSubmit={noticeForm.handleSubmit(async (v) => {
            try { await moveOutNotice.mutateAsync({ notice_date: v.notice_date, intended_move_out_date: v.intended_move_out_date, notes: v.notes }); toast.success("Notice recorded"); setMode("view"); }
            catch (e) { toast.error(getErrorMessage(e, "Failed to record notice")); }
          })} className="space-y-4">
            <p className="font-semibold text-content">Record move-out notice</p>
            <div className="grid gap-3 sm:grid-cols-2">
              <DatePicker label="Notice date *" {...noticeForm.register("notice_date")} error={noticeForm.formState.errors.notice_date?.message} />
              <DatePicker label="Intended move-out date *" {...noticeForm.register("intended_move_out_date")} error={noticeForm.formState.errors.intended_move_out_date?.message} />
            </div>
            <Field label="Notes"><textarea {...noticeForm.register("notes")} rows={2} className={inputCls} /></Field>
            <div className="flex justify-end gap-2">
              <Button type="button" variant="ghost" onClick={() => setMode("view")}>Cancel</Button>
              <Button type="submit" loading={moveOutNotice.isPending}>Record notice</Button>
            </div>
          </form>
        </Card>
      )}

      {mode === "moveout" && (
        <Card padding="md">
          <form onSubmit={moveOutForm.handleSubmit(async (v) => {
            try {
              await moveOut.mutateAsync({ move_out_date: v.move_out_date, notes: v.notes });
              setMode("view");
              // The deposit is the next thing to deal with, so go straight to it.
              if (canManageCredit && Number(tenant.deposit_paid) > 0) {
                toast.success("Tenant moved out. Now settle the deposit.");
                navigate(`/tenants/${id}/deposit/settle`);
              } else {
                toast.success("Tenant moved out");
              }
            } catch (e) { toast.error(getErrorMessage(e, "Failed to process move-out")); }
          })} className="space-y-4">
            <div className="rounded-md bg-status-unpaid/8 p-3 text-sm text-status-unpaid flex items-center gap-2">
              <AlertTriangle className="h-4 w-4 shrink-0" />
              This will move the tenant out and free up the unit.
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <DatePicker label="Move-out date *" {...moveOutForm.register("move_out_date")} error={moveOutForm.formState.errors.move_out_date?.message} />
            </div>
            {Number(tenant.deposit_paid) > 0 && (
              <p className="-mt-1 text-[11px] text-content-muted">
                Deposit held: {KES(tenant.deposit_paid)}. You&apos;ll settle it next — deductions, refund and a statement for the tenant.
              </p>
            )}
            <Field label="Notes"><textarea {...moveOutForm.register("notes")} rows={2} className={inputCls} /></Field>
            <div className="flex justify-end gap-2">
              <Button type="button" variant="ghost" onClick={() => setMode("view")}>Cancel</Button>
              <Button type="submit" variant="danger" loading={moveOut.isPending}><LogOut className="h-4 w-4" /> Confirm move-out</Button>
            </div>
          </form>
        </Card>
      )}

      {mode === "movein" && (
        <Card padding="md">
          <MoveInAgainForm tenant={tenant} onCancel={() => setMode("view")} />
        </Card>
      )}

      {/* A returning tenant has one row per letting; link them together. */}
      {tenancies.length > 1 && (
        <Card padding="md">
          <p className="text-xs uppercase tracking-wider text-content-muted">Tenancies</p>
          <ul className="mt-2 divide-y divide-border text-sm">
            {tenancies.map((t) => (
              <li key={t.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                {t.id === tenant.id ? (
                  <span className="font-medium text-content">{t.building_name} · {t.unit_label} (this tenancy)</span>
                ) : (
                  <Link to={`/tenants/${t.id}`} className="font-medium text-sage-700 hover:underline">
                    {t.building_name} · {t.unit_label}
                  </Link>
                )}
                <span className="text-content-muted tabular-nums">
                  {toDayFirst(t.move_in_date)} – {t.move_out_date ? toDayFirst(t.move_out_date) : "present"}
                  {" · "}{t.status_display}
                </span>
              </li>
            ))}
          </ul>
        </Card>
      )}

      {/* Contact + finance summary */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Card padding="md">
          <p className="text-xs uppercase tracking-wider text-content-muted">Status</p>
          <div className="mt-2 flex flex-wrap items-center gap-1">
            <Badge tone={tenant.status === "active" ? "sage" : tenant.status === "notice_given" ? "ochre" : "neutral"} withDot>
              {tenant.status_display}
            </Badge>
            {/* Otherwise the page reads as a tenant who simply never owes
                anything, with nothing to say the rent run skips them. */}
            {tenant.is_billable === false && <Badge tone="neutral">Rent-free</Badge>}
            {tenant.vat_exempt && <Badge tone="neutral">No VAT</Badge>}
          </div>
        </Card>
        <Card padding="md">
          <p className="text-xs uppercase tracking-wider text-content-muted">Monthly rent</p>
          <p className="mt-2 font-semibold tabular-nums text-content">{KES(tenant.monthly_rent)}</p>
          {tenant.is_billable === false && (
            <p className="mt-1 text-[11px] text-ink-500">
              Not charged - excluded from billing, reminders and statements.
            </p>
          )}
        </Card>
        {/* The rule is one month's rent — three for a commercial letting — and
            the card names it under the figure held, so the reader knows what
            the deposit was meant to be. Where a different figure was agreed,
            Edit records it and the card shows that instead. */}
        <Card padding="md" id="deposit">
          <p className="text-xs uppercase tracking-wider text-content-muted">Rent security deposit</p>
          <p className="mt-2 font-semibold tabular-nums text-content">{KES(tenant.deposit_paid)}</p>
          <p className="mt-1 text-xs text-content-muted">
            {depositAgreed ? `${KES(tenant.expected_deposit)} agreed` : depositRule}
          </p>
          {canManageCredit && <DepositSettlementLinks tenantId={tenant.id} />}
        </Card>
        {/* Balance: what the tenant owes, or the Credit on Account they hold.
            A credit is the other side of the same figure, so it lives here
            rather than on a card of its own. */}
        <Card padding="md">
          <p className="text-xs uppercase tracking-wider text-content-muted">
            {owedNow < 0 ? "Credit on Account" : "Balance"}
          </p>
          <p className={cn("mt-2 font-semibold tabular-nums", owedNow > 0 ? "text-orange-600" : "text-sage-600")}>
            {owedNow < 0 ? KES(-owedNow) : owedNow > 0 ? `Owes ${KES(owedNow)}` : formatBalanceKES(owedNow)}
          </p>
          <p className="mt-1 text-xs text-content-muted">
            {owedNow < 0 ? "Applies to next invoice" : thisMonth?.label}
            {creditsHeld > 0 && ` · ${KES(creditsHeld)} held`}
            {refundsToSend > 0 && ` · ${KES(refundsToSend)} refund to send`}
          </p>
          {canManageCredit && (
            <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs">
              {refundable > 0 && (
                <Link to={`/tenants/${id}/credits/refund`} className="-my-2 inline-flex items-center gap-1 py-2 text-teal-700 hover:underline">
                  <Send className="h-3 w-3" /> Refund Credit
                </Link>
              )}
              <a href="#credit-history" className="-my-2 inline-flex items-center gap-1 py-2 text-teal-700 hover:underline">
                <History className="h-3 w-3" /> Credit History
              </a>
            </div>
          )}
        </Card>
      </div>

      {/* Contact. The statement names a contact person against the phone number
          for company tenants — you ring the person, not the entity — so it sits
          with the number rather than off on its own. */}
      <Card padding="md">
        <p className="mb-3 font-semibold text-content">Contact</p>
        <div className="flex flex-wrap gap-6 text-sm">
          <span className="inline-flex items-center gap-2">
            <a href={`tel:${tenant.phone}`} className="inline-flex items-center gap-2 text-sage-600">
              <Phone className="h-4 w-4" /> {tenant.phone}
            </a>
            {tenant.care_of && <span className="text-content-muted">· {tenant.care_of}</span>}
          </span>
          {tenant.email && (
            <a href={`mailto:${tenant.email}`} className="inline-flex items-center gap-2 text-sage-600">
              <Mail className="h-4 w-4" /> {tenant.email}
            </a>
          )}
          {tenant.id_number && <span className="text-content-muted">ID: {tenant.id_number}</span>}
          {tenant.kra_pin && <span className="text-content-muted">KRA: {tenant.kra_pin}</span>}
        </div>
      </Card>

      {/* Payment history */}
      <Card padding="none">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline px-5 py-4">
          <div>
            <h2 className="font-semibold text-content">Payment history</h2>
            {allPayments.length > 0 && (
              <p className="text-xs text-content-muted">
                {paymentRows.length} {paymentRows.length === 1 ? "payment" : "payments"} · {KES(paymentTotal)} received
                {paymentRows.some((p) => p.is_void) ? " (voided excluded)" : ""}
              </p>
            )}
          </div>
          {allPayments.length > 0 && (
            <select
              aria-label="Payment history period"
              value={payFilter}
              onChange={(e) => setPayFilter(e.target.value)}
              className="rounded-md border border-border bg-surface py-1.5 pl-3 pr-8 text-sm text-content focus:border-teal-600 focus:outline-none focus:ring-2 focus:ring-ring/25"
            >
              {RENT_ROLL_PRESETS.map((p) => (
                <option key={p.value} value={p.value}>{p.label}</option>
              ))}
              <optgroup label="Month paid">
                {paymentMonths.map((m) => (
                  <option key={m.value} value={m.value}>{m.label}</option>
                ))}
              </optgroup>
            </select>
          )}
        </div>
        {paymentRows.length ? (
          <>
          <div className="hidden md:block">
          <Table minWidth={720}>
            <THead>
              <TR>
                <TH>Date</TH><TH>Period</TH><TH>Method</TH><TH>Reference</TH><TH className="text-right">Amount</TH>
                {canManageCredit && <TH aria-label="Actions" />}
              </TR>
            </THead>
            <TBody>
              {paymentRows.map((p) => (
                <TR key={p.id}>
                  <TD className="text-content-muted">{toDayFirst(p.payment_date)}</TD>
                  <TD>{p.period_month}/{p.period_year}</TD>
                  <TD><Badge tone="neutral">{p.source || "—"}</Badge></TD>
                  <TD className="font-mono text-xs text-content-muted">
                    <div className="flex items-center gap-2">
                      {p.reference || "—"}
                      {p.is_void && (
                        <Badge tone="unpaid" title={p.void_reason || undefined}>Void</Badge>
                      )}
                    </div>
                    {p.is_void && p.void_reason && (
                      <p className="mt-0.5 max-w-xs whitespace-normal font-sans text-[11px] text-content-muted">
                        {p.void_reason}
                      </p>
                    )}
                  </TD>
                  <TD
                    className={cn(
                      "text-right font-medium tabular-nums",
                      p.is_void ? "text-content-muted line-through" : "text-content",
                    )}
                  >
                    {KES(p.amount)}
                  </TD>
                  {canManageCredit && (
                    <TD className="text-right">
                      {!p.is_void && (
                        <button
                          type="button"
                          onClick={() => voidPayment(p)}
                          className="inline-flex items-center gap-1 rounded px-1.5 py-1 text-xs font-medium text-ink-500 transition-colors hover:bg-danger-soft hover:text-danger"
                          title="Void this payment"
                          aria-label={`Void payment of KES ${p.amount} on ${toDayFirst(p.payment_date)}`}
                        >
                          <Undo2 className="h-3.5 w-3.5" /> Void
                        </button>
                      )}
                    </TD>
                  )}
                </TR>
              ))}
            </TBody>
          </Table>
          </div>
          {/* Phones: one card per payment, so the amount is never off-screen. */}
          <ul className="divide-y divide-hairline md:hidden">
            {paymentRows.map((p) => (
              <li key={p.id} className="px-4 py-3">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-content">{toDayFirst(p.payment_date)}</p>
                    <p className="text-xs text-content-muted">For {p.period_month}/{p.period_year}</p>
                  </div>
                  <p
                    className={cn(
                      "shrink-0 text-sm font-semibold tabular-nums",
                      p.is_void ? "text-content-muted line-through" : "text-content",
                    )}
                  >
                    {KES(p.amount)}
                  </p>
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <Badge tone="neutral">{p.source || "—"}</Badge>
                  <span className="min-w-0 truncate font-mono text-xs text-content-muted">{p.reference || "—"}</span>
                  {p.is_void && <Badge tone="unpaid" title={p.void_reason || undefined}>Void</Badge>}
                  {canManageCredit && !p.is_void && (
                    <button
                      type="button"
                      onClick={() => voidPayment(p)}
                      className="ml-auto inline-flex min-h-9 items-center gap-1 rounded-md px-2 text-xs font-medium text-ink-500 transition-colors hover:bg-danger-soft hover:text-danger"
                      aria-label={`Void payment of KES ${p.amount} on ${toDayFirst(p.payment_date)}`}
                    >
                      <Undo2 className="h-3.5 w-3.5" /> Void
                    </button>
                  )}
                </div>
                {p.is_void && p.void_reason && (
                  <p className="mt-1 text-xs text-content-muted">{p.void_reason}</p>
                )}
              </li>
            ))}
          </ul>
          </>
        ) : (
          <p className="px-5 py-6 text-sm text-content-muted">
            {allPayments.length
              ? "No payments in this period. Pick a wider range above."
              : "No payments recorded yet."}
          </p>
        )}
      </Card>

      {voidTarget && (
        <VoidPaymentModal payment={voidTarget} onClose={() => setVoidTarget(null)} />
      )}

      {/* Combined commercial space — the units this tenancy occupies. Changing
          it moves the rent, so it takes the record-money privilege. */}
      <SpacePanel tenant={tenant} canManage={Boolean(user?.can_record_money)} />

      {/* Credits & refunds — Credit History, Refund Credit, Void. */}
      <CreditsPanel tenantId={tenant.id} tenantName={tenant.full_name} canManage={canManageCredit} />

      {/* Monthly rent roll — one row per month, extends itself as billing posts.
          VAT gets its own column for commercial units, matching the statement;
          residential is exempt, so the column is hidden rather than showing a
          row of dashes. */}
      <Card padding="none">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline px-5 py-4">
          <div>
            <h2 className="font-semibold text-content">Monthly rent roll</h2>
            <p className="text-xs text-content-muted">
              Arrears b/f + rent + other charges + refunds − payments − credits. A new row appears each month.
            </p>
          </div>
          {ledger.length > 0 && (
            <select
              aria-label="Rent roll period"
              value={rollFilter}
              onChange={(e) => setRollFilter(e.target.value)}
              className="rounded-md border border-border bg-surface py-1.5 pl-3 pr-8 text-sm text-content focus:border-teal-600 focus:outline-none focus:ring-2 focus:ring-ring/25"
            >
              {RENT_ROLL_PRESETS.map((p) => (
                <option key={p.value} value={p.value}>{p.label}</option>
              ))}
              <optgroup label="Month">
                {[...ledger].reverse().map((m) => (
                  <option key={m.period} value={rowMonthValue(m)}>{m.label}</option>
                ))}
              </optgroup>
            </select>
          )}
        </div>
        {rollRows.length ? (
          <>
          <div className="hidden md:block">
          <Table minWidth={940}>
            <THead>
              <TR>
                <TH>Month</TH>
                <TH className="text-right">Arrears b/f</TH>
                <TH className="text-right">Rent</TH>
                {showVat && <TH className="text-right">16% VAT</TH>}
                <TH className="text-right">Other charges</TH>
                {showRefunds && <TH className="text-right">Refunds</TH>}
                <TH className="text-right">Total due</TH>
                <TH className="text-right">Payment made</TH>
                {showCredits && <TH className="text-right">Credits</TH>}
                <TH className="text-right">Balance</TH>
              </TR>
            </THead>
            <TBody>
              {rollRows.map((m) => {
                const balance = Number(m.balance);
                return (
                  <TR key={m.period}>
                    <TD className="whitespace-nowrap">{m.label}</TD>
                    <TD className="text-right tabular-nums text-content-muted">{KES(m.brought_forward)}</TD>
                    <TD className="text-right tabular-nums">{KES(m.rent)}</TD>
                    {showVat && (
                      <TD className="text-right tabular-nums text-content-muted">
                        {Number(m.vat) ? KES(m.vat) : "—"}
                      </TD>
                    )}
                    <TD className="text-right tabular-nums text-content-muted">
                      {Number(m.other_charges) ? KES(m.other_charges) : "—"}
                    </TD>
                    {showRefunds && (
                      <TD className="text-right tabular-nums text-content-muted">
                        {Number(m.refunds ?? 0) ? KES(m.refunds) : "—"}
                      </TD>
                    )}
                    <TD className="text-right tabular-nums">{KES(m.total_due)}</TD>
                    <TD className="text-right tabular-nums text-sage-600">{KES(m.paid)}</TD>
                    {showCredits && (
                      <TD className="text-right tabular-nums text-sage-600">
                        {Number(m.credits ?? 0) ? KES(m.credits) : "—"}
                      </TD>
                    )}
                    <TD className={cn(
                      "text-right font-medium tabular-nums",
                      balance > 0 ? "text-orange-600" : "text-sage-600",
                    )}>
                      {formatBalanceKES(balance)}
                    </TD>
                  </TR>
                );
              })}
            </TBody>
          </Table>
          </div>
          {/* Phones: one card per month, balance up top where it is seen first. */}
          <ul className="divide-y divide-hairline md:hidden">
            {rollRows.map((m) => {
              const balance = Number(m.balance);
              const lines: [string, string, string?][] = [
                ["Arrears b/f", KES(m.brought_forward)],
                ["Rent", KES(m.rent)],
                ...(showVat ? [["16% VAT", Number(m.vat) ? KES(m.vat) : "—"] as [string, string]] : []),
                ["Other charges", Number(m.other_charges) ? KES(m.other_charges) : "—"],
                ...(showRefunds ? [["Refunds", Number(m.refunds ?? 0) ? KES(m.refunds) : "—"] as [string, string]] : []),
                ["Total due", KES(m.total_due)],
                ["Payment made", KES(m.paid), "text-sage-600"],
                ...(showCredits ? [["Credits", Number(m.credits ?? 0) ? KES(m.credits) : "—", "text-sage-600"] as [string, string, string]] : []),
              ];
              return (
                <li key={m.period} className="px-4 py-3">
                  <div className="flex items-baseline justify-between gap-3">
                    <p className="text-sm font-medium text-content">{m.label}</p>
                    <p className={cn(
                      "text-sm font-semibold tabular-nums",
                      balance > 0 ? "text-orange-600" : "text-sage-600",
                    )}>
                      {formatBalanceKES(balance)}
                    </p>
                  </div>
                  <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
                    {lines.map(([label, value, tone]) => (
                      <div key={label} className="flex justify-between gap-2">
                        <dt className="text-content-muted">{label}</dt>
                        <dd className={cn("tabular-nums", tone ?? "text-content")}>{value}</dd>
                      </div>
                    ))}
                  </dl>
                </li>
              );
            })}
          </ul>
          </>
        ) : ledger.length ? (
          <p className="px-5 py-6 text-sm text-content-muted">
            No rent-roll rows in this period.{" "}
            <button type="button" className="font-medium text-teal-700 hover:underline" onClick={() => setRollFilter("all")}>
              Show all months
            </button>
          </p>
        ) : (
          <p className="px-5 py-6 text-sm text-content-muted">
            Nothing billed yet — the first row appears once rent is charged for a month.
          </p>
        )}
      </Card>

      {/* KYC last. It is reviewed once at onboarding, while the money above it
          is what anyone opening this page is usually here to read. */}
      <KycPanel tenant={tenant} />

      {reminding && <RemindModal tenant={tenant} onClose={() => setReminding(false)} />}
    </div>
  );
}
