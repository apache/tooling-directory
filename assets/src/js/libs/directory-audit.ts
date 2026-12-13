// The directory's audit log, as the Secretary's page reads it: every change to LDAP the directory made,
// and every one it saw somebody else make, with whoever LDAP names as having made it.

import { jsonRequest } from '@/js/http';

export interface AuditRow {
  id: number;
  at: string;
  /** the entry's dn */
  entry: string;
  /** `member`, `owner`, `account`, `name` or `mail` */
  attribute: string;
  /** `added`, `removed` or `changed` */
  change: string;
  value: string | null;
  before: string | null;
  /** a uid, `directory` for the directory's own writes, a service account's dn, or nobody LDAP named */
  by: string | null;
  rosterChange: number | null;
  unexpected: boolean;
  /** `undone` or `kept`, for an unexpected change the Secretary settled; null while it is not */
  settledHow: string | null;
  settledBy: string | null;
}

export interface Comparison {
  /** false where this instance has no LDAP, and nothing is compared or seen */
  configured: boolean;
  checkedAt: string | null;
  differences: string[];
  /** a comparison since `checkedAt` that could not run, and why: the differences are the last it had */
  failedAt: string | null;
  failure: string | null;
}

/** The requests the page makes, so it can be driven without a server. */
export interface DirectoryApi {
  audit(unexpected: boolean): Promise<Response>;
  comparison(): Promise<Response>;
  undo(id: number): Promise<Response>;
  keep(id: number): Promise<Response>;
}

export const directoryApi: DirectoryApi = {
  audit: (unexpected) => fetch(`/api/directory/audit${unexpected ? '?unexpected=true' : ''}`, jsonRequest('GET')),
  comparison: () => fetch('/api/directory/comparison', jsonRequest('GET')),
  undo: (id) => fetch(`/api/directory/audit/${id}/undo`, jsonRequest('POST')),
  keep: (id) => fetch(`/api/directory/audit/${id}/keep`, jsonRequest('POST'))
};

/** Who LDAP names as the writer by: the directory itself, so said. */
export const BY_DIRECTORY = 'directory';

/** The entry's first part - `cn=board`, `uid=jorn` - which is what tells two entries apart; the rest is
 * where in the tree it is, and the same for every group of one kind. */
export function shortEntry(dn: string): string {
  return dn.split(',')[0];
}

/** Whether `by` is a person's uid rather than an account's dn or the directory. */
export function isPerson(by: string | null): by is string {
  return by !== null && by !== BY_DIRECTORY && !by.includes('=');
}

const ROLES: Record<string, string> = { member: 'a member', owner: 'an owner' };

/** What changed, in a sentence. */
export function describe(row: AuditRow): string {
  const value = row.value ?? '';
  if (row.attribute in ROLES) {
    return `${value} ${row.change === 'added' ? 'added as' : 'removed as'} ${ROLES[row.attribute]}`;
  }
  if (row.attribute === 'account') {
    return `the account ${value} ${row.change === 'added' ? 'appeared' : 'was removed'}`;
  }
  if (row.change === 'changed') {
    return `${row.attribute} changed from ${row.before ?? 'nothing'} to ${value || 'nothing'}`;
  }
  return `${row.attribute} ${row.change} ${value}`.trim();
}

/** What putting the row's change back writes, in a sentence: the opposite of what was done. */
export function putBack(row: AuditRow): string {
  const role = row.attribute === 'owner' ? 'an owner' : 'a member';
  return row.change === 'added'
    ? `take ${row.value} off ${shortEntry(row.entry)} as ${role}`
    : `put ${row.value} back on ${shortEntry(row.entry)} as ${role}`;
}
