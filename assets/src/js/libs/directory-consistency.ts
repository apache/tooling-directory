// What the directory's daily run finds in LDAP that does not hold together, as the Secretary's page
// reads it: project groups with no body, the committers group against the groups and the accounts, and
// banned or closed accounts. The server decides each finding (app/directory/consistency.py); this
// says them in words.

import { jsonRequest } from '@/js/http';

/** A project group that is no current body's, nor an incubating podling's. */
export interface NoBody {
  /** the group's cn */
  group: string;
  /** `ended`, `merged`, `graduated`, `retired`, `renamed` or `unknown` */
  was: string;
  /** the body's or the podling's name, where there is one */
  name: string | null;
  /** the body an ended one merged into, or a renamed podling's name now */
  now: string | null;
}

/** A project group's owners and members who are not in the committers group. */
interface Outside {
  group: string;
  uids: string[];
}

/** A banned or closed account whose locks disagree, or that is still in a group; or an open one whose
 * asf-banned bans nothing, which is listed in no group. */
export interface Closed {
  uid: string;
  /** `asf-banned` as written, null where it is absent */
  bannedAs: string | null;
  /** the login shell, null where there is none */
  shell: string | null;
  banned: boolean;
  noLogin: boolean;
  /** the groups it is still in, a project group's cn followed by `(owner)` where it owns it */
  groups: string[];
}

export interface Report {
  checkedAt: string;
  noBody: NoBody[];
  outside: Outside[];
  /** accounts that can log in and are not committers */
  notCommitters: string[];
  /** committers with no account */
  noAccount: string[];
  /** false where there is no role group, and the two committers groups are not compared */
  roleGroup: boolean;
  roleOnly: string[];
  unixOnly: string[];
  closed: Closed[];
  /** every banned or closed account, the listed ones among them */
  closedCount: number;
}

export interface Consistency {
  /** false where this instance has no LDAP */
  configured: boolean;
  /** null where it has not run since the directory started */
  report: Report | null;
  /** a run since the report that could not finish, and why: the report is the last it had */
  failedAt: string | null;
  failure: string | null;
}

/** The requests the card makes, so it can be driven without a server. */
export interface ConsistencyApi {
  consistency(): Promise<Response>;
}

export const consistencyApi: ConsistencyApi = {
  consistency: () => fetch('/api/directory/consistency', jsonRequest('GET'))
};

/** What a group with no body was the group of, in a phrase. */
export function wasThe(row: NoBody): string {
  const name = row.name ?? row.group;
  switch (row.was) {
    case 'ended':
      return `${name}, which ended`;
    case 'merged':
      return `${name}, merged into ${row.now ?? 'another body'}`;
    case 'graduated':
    case 'retired':
      return `${name}, a podling that ${row.was}`;
    case 'renamed':
      return `a podling now called ${row.now ?? 'something else'}`;
    case 'unknown':
      return 'nothing the roster knows of';
    default:
      return `${name}, a podling whose status is ${row.was}`;
  }
}

/** What is wrong with an account's two locks, or null where they agree. */
export function locks(row: Closed): string | null {
  if (!row.noLogin) {
    if (row.banned) {
      return 'banned, and its login shell still lets it in';
    }
    return row.bannedAs === null
      ? null
      : `asf-banned is "${row.bannedAs}", which bans nothing, and its login shell lets it in`;
  }
  if (row.banned) {
    return null;
  }
  return row.bannedAs === null
    ? 'its login shell lets nobody in, and it is not banned'
    : `its login shell lets nobody in, and asf-banned is "${row.bannedAs}" rather than "yes"`;
}

/** How many things the report lists - each group with no body, each person in each row, each account -
 * so a run that found nothing can say so in one line. */
export function findings(report: Report): number {
  return (
    report.noBody.length +
    report.outside.reduce((sum, row) => sum + row.uids.length, 0) +
    report.notCommitters.length +
    report.noAccount.length +
    report.roleOnly.length +
    report.unixOnly.length +
    report.closed.length
  );
}
