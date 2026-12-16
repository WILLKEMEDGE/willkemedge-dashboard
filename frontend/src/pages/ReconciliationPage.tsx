import { Scale, Split } from "lucide-react";
import { useMemo, useState } from "react";
import toast from "react-hot-toast";

import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorState,
  Modal,
  PageHeader,
  Skeleton,
  Table,
  TBody,
  TD,
  TH,
  THead,
  TR,
} from "@/components/ui";
import { SplitParts } from "@/features/payments/SplitParts";
import { allocate, newRow, type SplitRow } from "@/features/payments/splitMath";
import { TenantPicker } from "@/features/payments/TenantPicker";
import { toChoices, type TenantChoice } from "@/features/payments/tenantChoices";
import { useAuth } from "@/hooks/useAuth";
import { useTenants } from "@/hooks/useTenants";
import {
  useAssignCredit,
  useAssignCreditSplit,
  useCreditSplit,
  useUnmatchedCredits,
  type UnmatchedCredit,
} from "@/hooks/useUnmatchedCredits";
import { CAP, can } from "@/lib/access";
import { getErrorMessage } from "@/lib/apiError";

function formatKes(amount: string): string {
  const n = Number(amount);
  return Number.isFinite(n) ? `KES ${n.toLocaleString("en-KE")}` : `KES ${amount}`;
}

/**
 * Deposit / rent split for one credit. A new tenant's first transfer is usually
 * deposit and rent together; booked whole as rent the deposit went missing
 * (MR203). The deposit box starts at the server's default — the deposit still
 * to come on a new letting, otherwise 0 — and rent is whatever is left, so the
 * two always add up to the credit.
 */
function SplitFields({
  credit, deposit, onDeposit, stillToReceive, disabled,
}: {
  credit: UnmatchedCredit;
  deposit: string;
  onDeposit: (value: string) => void;
  stillToReceive?: string;
  disabled: boolean;
}) {
  const total = Number(credit.amount);
  const depositNum = Number(deposit || 0);
  const valid = Number.isFinite(depositNum) && depositNum >= 0 && depositNum <= total;
  return (
    <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-ink-500">
      <label className="flex items-center gap-1.5">
        Deposit
        <input
          inputMode="decimal"
          value={deposit}
          onChange={(e) => onDeposit(e.target.value)}
          disabled={disabled}
          aria-label={`Deposit part of credit ${credit.transaction_id}`}
          aria-invalid={!valid}
          className="w-24 rounded-md border border-border bg-surface px-2 py-1 text-right text-xs text-ink-900"
        />
      </label>
      <span>
        Rent <span className="font-medium text-ink-900">
          {valid ? formatKes(String(total - depositNum)) : "—"}
        </span>
      </span>
      {!valid && <span className="text-status-unpaid">Between 0 and {formatKes(credit.amount)}</span>}
      {valid && Number(stillToReceive ?? 0) > 0 && (
        <span>Deposit still to receive {formatKes(stillToReceive ?? "0")}</span>
      )}
    </div>
  );
}

/**
 * One credit shared across several tenancies: a company paying two lettings
 * with one cheque. Each part clears that tenancy's oldest unpaid months first,
 * exactly as a single assign does, so there are no months to choose. It saves
 * only when the parts add up to the credit and no tenancy appears twice.
 */
function SplitDialog({
  credit,
  tenants,
  initialTenant,
  onDone,
}: {
  credit: UnmatchedCredit;
  tenants: TenantChoice[];
  initialTenant: number | null;
  onDone: () => void;
}) {
  const now = new Date();
  const period = { month: now.getMonth() + 1, year: now.getFullYear() };
  const [rows, setRows] = useState<SplitRow[]>(() => [
    { ...newRow(period.month, period.year), tenant: initialTenant },
    newRow(period.month, period.year),
  ]);
  const splitAssign = useAssignCreditSplit();

  const allocation = allocate(credit.amount, rows);
  const chosen = rows.map((r) => r.tenant).filter((t): t is number => t !== null);
  const problems = [
    ...allocation.problems,
    ...(new Set(chosen).size !== chosen.length ? ["Each tenancy can appear only once."] : []),
  ];

  const submit = () =>
    splitAssign.mutate(
      {
        id: credit.id,
        parts: rows.map((r) => ({ tenant: r.tenant as number, amount: r.amount.replace(/,/g, "").trim() })),
      },
      {
        onSuccess: (res) => {
          toast.success(res.detail);
          onDone();
        },
        onError: (err) => toast.error(getErrorMessage(err)),
      },
    );

  return (
    <Modal
      open
      onClose={onDone}
      size="xl"
      eyebrow="Reconciliation"
      title={`Split ${formatKes(credit.amount)} across units`}
      closeOnBackdrop={false}
      footer={
        <>
          <Button variant="ghost" onClick={onDone} disabled={splitAssign.isPending}>
            Cancel
          </Button>
          <Button
            onClick={submit}
            loading={splitAssign.isPending}
            disabled={splitAssign.isPending || problems.length > 0}
          >
            Record split
          </Button>
        </>
      }
    >
      <div className="space-y-4">
      <div className="text-sm">
        <p className="text-ink-900">
          <span className="font-medium">{credit.transaction_id}</span>
          {credit.narration && <span className="text-ink-500"> · {credit.narration}</span>}
        </p>
        <p className="mt-1 text-xs text-ink-500">
          For one payment that covers several lettings. Each part is booked as rent and clears that
          tenancy&apos;s oldest unpaid months first. For a deposit, use the single Assign.
        </p>
      </div>
      <SplitParts
        rows={rows}
        onChange={setRows}
        choices={tenants}
        allocation={allocation}
        defaultPeriod={period}
        disabled={splitAssign.isPending}
        showPeriod={false}
      />
      {problems.length > 0 && (
        <p className="text-xs text-status-unpaid" aria-live="polite">{problems[0]}</p>
      )}
      </div>
    </Modal>
  );
}

function CreditRow({
  credit,
  tenants,
}: {
  credit: UnmatchedCredit;
  tenants: TenantChoice[];
}) {
  const [tenantId, setTenantId] = useState<number | null>(null);
  // null = not touched since the tenant was picked: show the server default.
  const [deposit, setDeposit] = useState<string | null>(null);
  const [splitting, setSplitting] = useState(false);
  const assign = useAssignCredit();
  const split = useCreditSplit(credit.id, tenantId);
  const depositValue = deposit ?? (split.data ? String(Number(split.data.deposit_amount)) : "0");
  const depositNum = Number(depositValue || 0);
  const splitValid = Number.isFinite(depositNum) && depositNum >= 0 && depositNum <= Number(credit.amount);

  // Viewers and auditors see what's waiting; assigning it posts money.
  const { user } = useAuth();
  const canAssign = can(user, CAP.RECORD_MONEY);

  const pickTenant = (id: number | null) => {
    setTenantId(id);
    setDeposit(null);
  };

  const handleAssign = () => {
    if (tenantId === null) {
      toast.error("Pick a tenant to assign this credit to.");
      return;
    }
    assign.mutate(
      { id: credit.id, tenant: tenantId, deposit_amount: String(depositNum) },
      {
        onSuccess: (res) => toast.success(res.detail),
        onError: (err) => toast.error(getErrorMessage(err)),
      },
    );
  };

  const hint = [credit.payer_hint.name, credit.payer_hint.phone].filter(Boolean).join(" · ");

  return (
    <TR>
      <TD className="font-medium text-ink-900">
        {formatKes(credit.amount)}
        <p className="text-[11px] font-normal text-ink-400">{credit.transaction_id}</p>
      </TD>
      <TD className="text-ink-500">
        <Badge tone="neutral">{credit.channel || "bank"}</Badge>
        {credit.void_requeue_count > 0 && (
          <Badge tone="coral" className="ml-1.5">Returned from void</Badge>
        )}
      </TD>
      <TD className="max-w-xs">
        <p className="truncate text-[11px] text-ink-500">{credit.narration || "—"}</p>
        {hint && <p className="truncate text-[11px] text-ink-400">Payer: {hint}</p>}
        {credit.detail && (
          <p className="truncate text-[11px] text-status-unpaid">{credit.detail}</p>
        )}
      </TD>
      <TD className="text-[11px] text-ink-400">
        {new Date(credit.received_at).toLocaleString()}
      </TD>
      <TD>
        {!canAssign ? (
          <span className="text-xs text-ink-500">Assigning needs permission to record money.</span>
        ) : (
        <>
        <div className="flex items-center gap-2">
          <TenantPicker
            choices={tenants}
            value={tenantId}
            onChange={pickTenant}
            disabled={assign.isPending}
            suggestion={credit.payer_hint.name}
            ariaLabel={`Assign credit ${credit.transaction_id} to tenant`}
          />
          <Button
            onClick={handleAssign}
            disabled={
              splitting || assign.isPending || tenantId === null || split.isLoading || !splitValid
            }
          >
            {assign.isPending ? "Assigning…" : "Assign"}
          </Button>
        </div>
        {!splitting && (
          <button
            type="button"
            onClick={() => setSplitting(true)}
            disabled={assign.isPending}
            className="mt-2 inline-flex items-center gap-1 text-[11px] font-medium text-sage-700 hover:text-ink-900 disabled:opacity-40 dark:text-sage-400"
          >
            <Split className="h-3 w-3" />
            Split across units
          </button>
        )}
        {tenantId !== null && !splitting && (
          <SplitFields
            credit={credit}
            deposit={depositValue}
            onDeposit={setDeposit}
            stillToReceive={split.data?.deposit_still_to_receive}
            disabled={assign.isPending || split.isLoading}
          />
        )}
        </>
        )}
      </TD>
        {splitting && canAssign && (
          <SplitDialog
            credit={credit}
            tenants={tenants}
            initialTenant={tenantId}
            onDone={() => setSplitting(false)}
          />
        )}
    </TR>
  );
}

export default function ReconciliationPage() {
  const { data: credits, isLoading, isError, refetch } = useUnmatchedCredits();
  // Every tenancy, not just the active ones. A tenant on notice still owes rent
  // and one who has moved out may still be settling arrears — filtering to
  // "active" meant Elimisha's PesaLink credit could not be assigned at all,
  // because they had given notice.
  const { data: tenants } = useTenants();
  const tenantOptions = useMemo(() => toChoices(tenants), [tenants]);

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Payments"
        title="Reconciliation"
        description="Bank credits we couldn't automatically match to a tenant. Assign each one to record the payment."
      />

      <Card className="p-5">
        {isLoading ? (
          <div className="space-y-2">
            {Array.from({ length: 4 }).map((_, i) => (
              <Skeleton key={i} className="h-12" />
            ))}
          </div>
        ) : isError ? (
          <ErrorState
            title="Unmatched credits could not be loaded."
            description="The reconciliation queue did not come back. This is usually temporary."
            onRetry={() => void refetch()}
          />
        ) : !credits?.length ? (
          <EmptyState
            icon={<Scale className="h-5 w-5" />}
            title="Nothing to reconcile"
            description="Every bank credit has been matched to a tenant. New unmatched credits will appear here."
          />
        ) : (
          <div className="overflow-x-auto">
            <Table minWidth={900}>
              <THead>
                <TR>
                  <TH>Amount</TH>
                  <TH>Channel</TH>
                  <TH>Narration / Reason</TH>
                  <TH>Received</TH>
                  <TH>Assign to tenant</TH>
                </TR>
              </THead>
              <TBody>
                {credits.map((credit) => (
                  <CreditRow key={credit.id} credit={credit} tenants={tenantOptions} />
                ))}
              </TBody>
            </Table>
          </div>
        )}
      </Card>
    </div>
  );
}
