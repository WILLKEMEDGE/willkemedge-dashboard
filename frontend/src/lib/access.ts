/**
 * What the signed-in person may do, as the API told us (`/auth/me/` →
 * `capabilities`). Mirrors backend/apps/accounts/access.py.
 *
 * This only decides what is worth showing - menus, pages, buttons. The API
 * enforces the same rules on every request whatever the browser shows.
 */
import type { StoredUser } from "@/lib/authStorage";

const ROLE_NAMES: Record<string, string> = {
  owner: "Owner",
  accountant: "Accountant",
  auditor: "Auditor",
  caretaker: "Caretaker",
  viewer: "Viewer",
};

/** The role to show under someone's name: the superadmin first, then their role. */
export function roleLabel(user: StoredUser | null | undefined): string {
  if (!user) return "";
  if (user.is_superuser) return "Superadmin";
  return ROLE_NAMES[user.role ?? ""] ?? "User";
}

/** Their name if the account has one; otherwise the superadmin is "Superadmin"
 *  and anyone else goes by the front of their email. */
export function userName(user: StoredUser | null | undefined): string {
  if (!user) return "";
  const full = [user.first_name, user.last_name].map((s) => s?.trim()).filter(Boolean).join(" ");
  if (full) return full;
  if (user.is_superuser) return "Superadmin";
  return user.email?.split("@")[0] || roleLabel(user);
}

export const CAP = {
  VIEW_FINANCE: "view_finance",
  RECORD_MONEY: "record_money",
  FORGIVE_MONEY: "forgive_money",
  VIEW_PROPERTY: "view_property",
  MANAGE_PROPERTY: "manage_property",
  RECORD_WATER: "record_water",
  LOG_MAINTENANCE: "log_maintenance",
  SEND_MESSAGES: "send_messages",
  VIEW_ACTIVITY: "view_activity",
  MANAGE_USERS: "manage_users",
  MANAGE_MESSAGING: "manage_messaging",
  REPORT_PROBLEMS: "report_problems",
} as const;

export type Capability = (typeof CAP)[keyof typeof CAP];

export function capabilitiesOf(user: StoredUser | null | undefined): Capability[] {
  if (!user) return [];
  // A session saved before capabilities existed has none; `/auth/me/` refreshes
  // it on load, so until then it is shown nothing rather than guessed at.
  return (user.capabilities as Capability[] | undefined) ?? [];
}

export function can(user: StoredUser | null | undefined, cap: Capability): boolean {
  return capabilitiesOf(user).includes(cap);
}

/**
 * Pages that need more than their menu entry says - the money screens that
 * hang off a tenant. Checked before the menu's own requirement.
 */
const SUB_ROUTES: [RegExp, Capability][] = [
  [/^\/tenants\/[^/]+\/(charges|credits|deposit)\b/, CAP.FORGIVE_MONEY],
  [/^\/buildings\/(new|[^/]+\/edit)\b/, CAP.MANAGE_PROPERTY],
];

export function subRouteRequirement(pathname: string): Capability | undefined {
  return SUB_ROUTES.find(([re]) => re.test(pathname))?.[1];
}
