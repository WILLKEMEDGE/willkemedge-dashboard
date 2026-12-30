import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/lib/api";

export type MessagingChannel = "sms" | "email";

export interface ChannelStatus {
  /** The switch in Settings. */
  on: boolean;
  /** The superadmin's lock on the server. Nothing sends while it is off. */
  server_allows: boolean;
  server_setting: string;
  /** Both of the above: messages are really going out. */
  sending: boolean;
  changed_at: string | null;
  changed_by: string | null;
}

export interface MessagingSwitches {
  channels: Record<MessagingChannel, ChannelStatus>;
  /** The server is holding back receipts, reminders and statements. */
  automatic_paused: boolean;
}

const KEY = ["notifications", "switches"];

export function useMessagingSwitches(enabled = true) {
  return useQuery<MessagingSwitches>({
    queryKey: KEY,
    enabled,
    queryFn: async () => (await api.get<MessagingSwitches>("/notifications/switches/")).data,
  });
}

export function useSetMessagingSwitch() {
  const qc = useQueryClient();
  return useMutation<MessagingSwitches, Error, { channel: MessagingChannel; on: boolean }>({
    mutationFn: async (body) => (await api.patch<MessagingSwitches>("/notifications/switches/", body)).data,
    onSuccess: (data) => qc.setQueryData(KEY, data),
    // Refused or lost: show what the server really has.
    onError: () => void qc.invalidateQueries({ queryKey: KEY }),
  });
}
