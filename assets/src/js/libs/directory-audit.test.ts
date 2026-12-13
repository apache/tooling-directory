import { afterEach, beforeEach, describe as group, expect, it, vi } from 'vitest';

import { describe, directoryApi, isPerson, putBack, shortEntry, type AuditRow } from '@/js/libs/directory-audit';

const row = (overrides: Partial<AuditRow>): AuditRow => ({
  id: 1,
  at: '2025-06-18T03:45:00+00:00',
  entry: 'cn=board,ou=groups,ou=services,dc=apache,dc=org',
  attribute: 'member',
  change: 'added',
  value: 'jorn',
  before: null,
  by: null,
  rosterChange: null,
  unexpected: false,
  settledHow: null,
  settledBy: null,
  ...overrides
});

group('a change to LDAP, in a sentence', () => {
  it('says who joined or left a group, and as what', () => {
    expect(describe(row({}))).toBe('jorn added as a member');
    expect(describe(row({ attribute: 'owner', change: 'removed', value: 'bt' }))).toBe('bt removed as an owner');
  });

  it("says an account came or went, and what an account's name or mail became", () => {
    expect(describe(row({ entry: 'uid=jorn,ou=people,dc=apache,dc=org', attribute: 'account', value: 'jorn' }))).toBe(
      'the account jorn appeared'
    );
    expect(describe(row({ attribute: 'name', change: 'changed', before: 'Jess Orn', value: 'Jessica Orn' }))).toBe(
      'name changed from Jess Orn to Jessica Orn'
    );
  });

  it('says any other change as its attribute, what happened and the value', () => {
    expect(describe(row({ attribute: 'mail', change: 'added', value: 'jorn@example.org' }))).toBe(
      'mail added jorn@example.org'
    );
    expect(describe(row({ attribute: 'mail', change: 'removed', value: null }))).toBe('mail removed');
  });
});

group('the entry and who changed it', () => {
  it('names an entry by its first part, which is what tells two of one kind apart', () => {
    expect(shortEntry('cn=pmc-chairs,ou=groups,ou=services,dc=apache,dc=org')).toBe('cn=pmc-chairs');
  });

  it("tells a person's uid from a service account and from the directory's own writes", () => {
    expect(isPerson('jorn')).toBe(true);
    expect(isPerson('cn=whimsy-rw,ou=users,ou=services,dc=apache,dc=org')).toBe(false);
    expect(isPerson('directory')).toBe(false);
    expect(isPerson(null)).toBe(false);
  });
});

group('directoryApi', () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    fetchMock = vi.fn(() => Promise.resolve(new Response('[]', { status: 200 })));
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const lastUrl = () => (fetchMock.mock.calls.at(-1) as [string])[0];

  it('asks for the whole audit, or only what changed round the roster', async () => {
    await directoryApi.audit(false);
    expect(lastUrl()).toBe('/api/directory/audit');
    await directoryApi.audit(true);
    expect(lastUrl()).toBe('/api/directory/audit?unexpected=true');
  });

  it('asks for the comparison', async () => {
    await directoryApi.comparison();
    expect(lastUrl()).toBe('/api/directory/comparison');
  });

  it('undoes or keeps one change, by its id, with a POST', async () => {
    await directoryApi.undo(7);
    expect([lastUrl(), (fetchMock.mock.calls.at(-1) as [string, RequestInit])[1].method]).toEqual([
      '/api/directory/audit/7/undo',
      'POST'
    ]);
    await directoryApi.keep(7);
    expect(lastUrl()).toBe('/api/directory/audit/7/keep');
  });
});

group('putBack', () => {
  it('says the opposite of what was done: off for an addition, back on for a removal', () => {
    expect(putBack(row({}))).toBe('take jorn off cn=board as a member');
    expect(putBack(row({ attribute: 'owner', change: 'removed', value: 'bt' }))).toBe(
      'put bt back on cn=board as an owner'
    );
  });
});
