/**
 * SMS and tenant email, on or off. The card sits in Settings for whoever may
 * flip them (the owner); the notice sits on Notifications for anyone about to
 * write a message that would not go out.
 */
import { AlertTriangle, Lock, Mail, MessageSquare, Send } from "lucide-react";
import { useState } from "react";
import toast from "react-hot-toast";
import { Link } from "react-router-dom";

import {
  Badge, Button, Card, CardHeader, CardTitle, ErrorState, Modal, Skeleton, Switch,
} from "@/components/ui";
import { useAuth } from "@/hooks/useAuth";
import {
  useMessagingSwitches, useSetMessagingSwitch, type ChannelStatus, type MessagingChannel,
} from "@/hooks/useMessagingSwitches";
import { CAP, can } from "@/lib/access";
import { getErrorMessage } from "@/lib/apiError";

const CHANNELS = [
  {
    key: "sms", name: "SMS", icon: MessageSquare,
    hint: "Texts to tenants, and SMS alerts to you and the office. Each one is paid for from the SMS credit.",
  },
  {
    key: "email", name: "Email to tenants", icon: Mail,
    hint: "Statements, receipts and notices. Password resets and staff alerts are always sent.",
  },
] as const satisfies readonly { key: MessagingChannel; name: string; icon: unknown; hint: string }[];

const day = (iso: string) =>
  new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });

function StateBadge({ status }: { status: ChannelStatus }) {
  if (!status.server_allows) return <Badge tone="neutral"><Lock className="h-3 w-3" /> Locked</Badge>;
  return status.on ? <Badge tone="paid" withDot>On</Badge> : <Badge tone="neutral" withDot>Off</Badge>;
}

export function MessagingSwitchesCard() {
  const { user } = useAuth();
  const { data, isLoading, isError, refetch } = useMessagingSwitches();
  const set = useSetMessagingSwitch();
  const [confirming, setConfirming] = useState<MessagingChannel | null>(null);
  const asked = CHANNELS.find((c) => c.key === confirming);

  const flip = async (channel: MessagingChannel, on: boolean) => {
    const { name } = CHANNELS.find((c) => c.key === channel)!;
    try {
      await set.mutateAsync({ channel, on });
      toast.success(`${name} turned ${on ? "on" : "off"}`);
    } catch (e) {
      toast.error(getErrorMessage(e, `Could not turn ${name} ${on ? "on" : "off"}`));
    }
    setConfirming(null);
  };

  return (
    <Card variant="glass" padding="md">
      <CardHeader>
        <div className="flex items-center gap-2">
          <Send className="h-4 w-4 text-sage-600" />
          <CardTitle>SMS and email</CardTitle>
        </div>
      </CardHeader>

      {isLoading ? (
        <div className="space-y-2"><Skeleton className="h-14" /><Skeleton className="h-14" /></div>
      ) : isError || !data ? (
        <ErrorState title="The SMS and email switches could not be loaded." onRetry={() => void refetch()} />
      ) : (
        <>
          <ul className="divide-y divide-border">
            {CHANNELS.map(({ key, name, icon: Icon, hint }) => {
              const status = data.channels[key];
              return (
                <li key={key} className="flex items-start gap-4 py-3.5">
                  <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-surface-sunk text-content-secondary">
                    <Icon className="h-4 w-4" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <label htmlFor={`messaging-${key}`} className="text-sm font-medium text-content">{name}</label>
                      <StateBadge status={status} />
                    </div>
                    <p className="mt-0.5 text-xs text-content-muted">{hint}</p>
                    {!status.server_allows ? (
                      <p className="mt-1 break-words text-xs text-content-secondary">
                        {user?.is_superuser
                          ? `Set ${status.server_setting}=true on the server to unlock this.`
                          : "Locked by the superadmin. Nothing is sent until they unlock it."}
                      </p>
                    ) : status.changed_at && status.changed_by ? (
                      <p className="mt-1 text-xs text-content-muted">
                        Last turned {status.on ? "on" : "off"} by {status.changed_by}, {day(status.changed_at)}
                      </p>
                    ) : null}
                  </div>
                  <Switch
                    id={`messaging-${key}`}
                    label={name}
                    checked={status.on}
                    // A locked channel can still be turned off, never on.
                    disabled={set.isPending || (!status.server_allows && !status.on)}
                    onChange={(on) => (on ? setConfirming(key) : void flip(key, false))}
                  />
                </li>
              );
            })}
          </ul>
          {data.automatic_paused && (
            <p className="mt-3 flex items-start gap-2 rounded-md bg-warning-soft px-3 py-2.5 text-xs text-content">
              <AlertTriangle className="mt-px h-3.5 w-3.5 shrink-0 text-warning" />
              Automatic messages (receipts, reminders and monthly statements) are paused on the server. Only
              messages someone sends by hand go out.
            </p>
          )}
        </>
      )}

      <Modal
        open={Boolean(asked)}
        onClose={() => setConfirming(null)}
        title={`Turn on ${asked?.name ?? ""}?`}
        size="md"
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={() => setConfirming(null)}>Cancel</Button>
            <Button onClick={() => asked && void flip(asked.key, true)} disabled={set.isPending}>
              {set.isPending ? "Turning on…" : "Turn on"}
            </Button>
          </div>
        }
      >
        <p className="text-sm text-content-secondary">
          {data?.automatic_paused
            ? "Messages sent by hand will start reaching tenants. Automatic ones stay paused on the server."
            : "Tenants will start getting real messages: receipts when they pay, rent reminders, and monthly statements."}
        </p>
        {!data?.automatic_paused && (
          <p className="mt-2 text-sm text-content-secondary">
            Old receipts and reminders held back while this was off are not sent. This month's statements that
            have not gone out yet will go on the next statement run.
          </p>
        )}
      </Modal>
    </Card>
  );
}

/** Says which channels will not send, or nothing when both will. */
export function MessagingOffNotice() {
  const { user } = useAuth();
  const { data } = useMessagingSwitches();
  const off = data ? CHANNELS.filter((c) => !data.channels[c.key].sending) : [];
  if (!off.length) return null;
  const names = off.map((c) => c.name).join(" and ");

  return (
    <div role="status" className="flex items-start gap-2.5 rounded-xl border border-warning/25 bg-warning-soft px-4 py-3 text-sm text-content">
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" />
      <p className="min-w-0">
        <span className="font-semibold">{names} {off.length > 1 ? "are" : "is"} off.</span>{" "}
        {off.length > 1 ? "Nothing sent from here will reach tenants." : "Messages on that channel will not reach tenants."}{" "}
        {can(user, CAP.MANAGE_MESSAGING) ? (
          <Link to="/settings" className="font-medium text-teal-700 underline hover:text-teal-800">Change in Settings</Link>
        ) : (
          "The owner can turn it on in Settings."
        )}
      </p>
    </div>
  );
}
