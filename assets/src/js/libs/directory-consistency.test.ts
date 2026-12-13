import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  consistencyApi,
  findings,
  locks,
  wasThe,
  type Closed,
  type NoBody,
  type Report
} from '@/js/libs/directory-consistency';

const noBody = (overrides: Partial<NoBody>): NoBody => ({
  group: 'gone',
  was: 'unknown',
  name: null,
  now: null,
  ...overrides
});

const closed = (overrides: Partial<Closed>): Closed => ({
  uid: 'gone',
  bannedAs: 'yes',
  shell: '/usr/bin/false',
  banned: true,
  noLogin: true,
  groups: [],
  ...overrides
});

const report = (overrides: Partial<Report> = {}): Report => ({
  checkedAt: '2025-06-18T03:45:00+00:00',
  noBody: [],
  outside: [],
  notCommitters: [],
  noAccount: [],
  roleGroup: true,
  roleOnly: [],
  unixOnly: [],
  closed: [],
  closedCount: 0,
  ...overrides
});

describe('a group with no body, in a phrase', () => {
  it('says which body it was the group of, and how that body ended', () => {
    expect(wasThe(noBody({ was: 'ended', name: 'Gone' }))).toBe('Gone, which ended');
    expect(wasThe(noBody({ was: 'merged', name: 'Folded', now: 'arbustum' }))).toBe('Folded, merged into arbustum');
  });

  it('says which podling it was, and what became of it', () => {
    expect(wasThe(noBody({ was: 'graduated', name: 'Grown' }))).toBe('Grown, a podling that graduated');
    expect(wasThe(noBody({ was: 'retired', name: 'Wilted' }))).toBe('Wilted, a podling that retired');
    expect(wasThe(noBody({ was: 'renamed', now: 'Newname' }))).toBe('a podling now called Newname');
  });

  it('says nothing is known, rather than guessing', () => {
    expect(wasThe(noBody({}))).toBe('nothing the roster knows of');
  });

  it('quotes a podling status it has no words for', () => {
    expect(wasThe(noBody({ was: 'dormant', name: 'Sleepy' }))).toBe('Sleepy, a podling whose status is dormant');
  });
});

describe("a closed account's locks", () => {
  it('says nothing where banned and shut out agree', () => {
    expect(locks(closed({}))).toBeNull();
  });

  it('says a banned account can still log in', () => {
    expect(locks(closed({ noLogin: false, shell: '/bin/bash' }))).toBe('banned, and its login shell still lets it in');
  });

  it('says a shut-out account is not banned, quoting asf-banned where it is set to something else', () => {
    expect(locks(closed({ banned: false, bannedAs: null }))).toBe(
      'its login shell lets nobody in, and it is not banned'
    );
    expect(locks(closed({ banned: false, bannedAs: 'true' }))).toBe(
      'its login shell lets nobody in, and asf-banned is "true" rather than "yes"'
    );
  });

  it('says an open account whose asf-banned bans nothing', () => {
    expect(locks(closed({ banned: false, noLogin: false, bannedAs: 'true', shell: '/bin/bash' }))).toBe(
      'asf-banned is "true", which bans nothing, and its login shell lets it in'
    );
  });
});

describe('the report as a whole', () => {
  it("counts every finding - each person in a group's row - and nothing that only says how the groups compare", () => {
    expect(findings(report({ roleGroup: false, closedCount: 40 }))).toBe(0);
    expect(
      findings(
        report({
          noBody: [noBody({})],
          outside: [{ group: 'arbustum', uids: ['a', 'b'] }],
          notCommitters: ['c'],
          noAccount: ['d'],
          roleOnly: ['e'],
          unixOnly: ['f'],
          closed: [closed({})]
        })
      )
    ).toBe(8);
  });
});

describe('consistencyApi', () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    fetchMock = vi.fn(() => Promise.resolve(new Response('{}', { status: 200 })));
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const lastUrl = () => (fetchMock.mock.calls.at(-1) as [string])[0];

  it('asks for the report', async () => {
    await consistencyApi.consistency();
    expect(lastUrl()).toBe('/api/directory/consistency');
  });
});
