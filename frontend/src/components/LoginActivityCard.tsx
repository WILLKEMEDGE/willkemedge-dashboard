import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, Shield, XCircle } from "lucide-react";

import {
  Badge,
  Card,
  CardHeader,
  CardTitle,
  EmptyState,
  ErrorState,
  Skeleton,
  Table,
  TBody,
  TD,
  TH,
  THead,
  TR,
} from "@/components/ui";
import { api } from "@/lib/api";

interface LoginAttempt {
  email: string;
  ip_address: string | null;
  user_agent: string;
  successful: boolean;
  attempted_at: string;
}

function useLoginAudit() {
  return useQuery<LoginAttempt[]>({
    queryKey: ["login-audit"],
    queryFn: async () => {
      const { data } = await api.get("/auth/login-audit/");
      return data;
    },
  });
}

/** Recent sign-in attempts. The API decides the scope: everyone's for those
 * allowed the activity log, otherwise only the signed-in person's own. */
export default function LoginActivityCard({ title }: { title: string }) {
  const { data: audit, isLoading, isError, refetch } = useLoginAudit();

  return (
    <Card variant="glass" padding="md">
      <CardHeader>
        <div className="flex items-center gap-2">
          <Shield className="h-4 w-4 text-coral-500" />
          <CardTitle>{title}</CardTitle>
        </div>
        {audit && <Badge tone="neutral">{audit.length} recent attempts</Badge>}
      </CardHeader>

      {isLoading ? (
        <div className="space-y-2">
          {Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="h-14" />
          ))}
        </div>
      ) : isError ? (
        <ErrorState
          title="Login activity could not be loaded."
          description="This is a security view — try again to see recent sign-in attempts."
          onRetry={() => refetch()}
        />
      ) : !audit?.length ? (
        <EmptyState
          icon={<Shield className="h-5 w-5" />}
          title="No login attempts recorded"
          description="Activity will appear here."
        />
      ) : (
        <Table minWidth={640}>
          <THead>
            <TR>
              <TH>Status</TH>
              <TH>Email</TH>
              <TH>IP address</TH>
              <TH>Time</TH>
            </TR>
          </THead>
          <TBody>
            {audit.map((a, i) => (
              <TR key={i}>
                <TD>
                  {a.successful ? (
                    <Badge tone="sage" withDot>
                      <CheckCircle2 className="h-3 w-3" />
                      Success
                    </Badge>
                  ) : (
                    <Badge tone="unpaid" withDot>
                      <XCircle className="h-3 w-3" />
                      Failed
                    </Badge>
                  )}
                </TD>
                <TD>{a.email}</TD>
                <TD className="font-mono text-[11px] text-ink-500">{a.ip_address || "—"}</TD>
                <TD className="text-ink-500">{new Date(a.attempted_at).toLocaleString()}</TD>
              </TR>
            ))}
          </TBody>
        </Table>
      )}
    </Card>
  );
}
