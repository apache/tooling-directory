import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';

import DirectoryConsistency from '@/js/components/DirectoryConsistency.svelte';
import type { Consistency, ConsistencyApi, Report } from '@/js/libs/directory-consistency';

// The Secretary's card on what does not hold together in LDAP. What counts as a finding is the
// server's (tests/directory/test_directory_consistency.py); what is asked here is that the card says each one,
// names the people in it, and says when the check last ran, that it has not, or that it could not.

const NAMES: Record<string, string> = { stranger: 'Sam Stranger', gone: 'Gail One', unixer: 'Una Nix' };
const PROFILES = 'https://agenda.example.org/users/';

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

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

const answered = (overrides: Partial<Consistency> = {}): Consistency => ({
  configured: true,
  report: null,
  failedAt: null,
  failure: null,
  ...overrides
});

const holding = (...answers: Response[]) => {
  const api = {
    consistency: vi.fn(async () => answers.shift() ?? json(answered()))
  } satisfies ConsistencyApi;
  return api;
};

const card = () => screen.findByRole('region', { name: 'Checked within LDAP' });

afterEach(() => vi.restoreAllMocks());

describe('the check within LDAP', () => {
  it('says there is no LDAP, and asks for no names', async () => {
    const names = vi.fn(async () => NAMES);
    render(DirectoryConsistency, { api: holding(json(answered({ configured: false }))), names });

    expect(await within(await card()).findByText('LDAP is not configured')).toBeTruthy();
    expect(names).not.toHaveBeenCalled();
  });

  it('says it has not run since the directory started', async () => {
    render(DirectoryConsistency, { api: holding(json(answered())) });
    expect(await within(await card()).findByText('Not checked since the directory started')).toBeTruthy();
  });

  it('says why the last run could not finish, where none has', async () => {
    const failure = answered({ failedAt: '2025-06-18T03:45:00+00:00', failure: 'LookupError: no cn=committers' });
    render(DirectoryConsistency, { api: holding(json(failure)) });

    const alert = await within(await card()).findByText(/could not run: LookupError: no cn=committers/);
    expect(alert.textContent).toContain('None has run since the directory started.');
  });

  it('lists each finding, with the names of the people in it', async () => {
    const found = report({
      noBody: [{ group: 'folded', was: 'merged', name: 'Folded', now: 'arbustum' }],
      outside: [{ group: 'arbustum', uids: ['stranger', 'ownerx'] }],
      noAccount: ['ghost'],
      unixOnly: ['unixer'],
      closed: [
        {
          uid: 'gone',
          bannedAs: 'yes',
          shell: '/bin/bash',
          banned: true,
          noLogin: false,
          groups: ['arbustum', 'committers']
        }
      ],
      closedCount: 12
    });
    render(DirectoryConsistency, {
      api: holding(json(answered({ report: found }))),
      names: async () => NAMES,
      profiles: PROFILES
    });
    const region = await card();

    const folded = (await within(region).findByText('cn=folded')).closest('tr')!;
    expect(folded.textContent).toContain('Folded, merged into arbustum');

    const outside = within(region).getByText('cn=arbustum').closest('tr')!;
    expect(within(outside).getByRole('link', { name: 'Sam Stranger (BAT)' }).getAttribute('href')).toBe(
      `${PROFILES}stranger`
    );
    // a uid with no name known is shown as itself
    expect(within(outside).getByRole('link', { name: 'ownerx (BAT)' }).getAttribute('href')).toBe(`${PROFILES}ownerx`);
    expect(within(region).getByText('A committer with no account').closest('tr')!.textContent).toContain('ghost');
    const unix = within(region).getByText('In the unix group and not the role group').closest('tr')!;
    expect(within(unix).getByRole('link', { name: 'Una Nix (BAT)' }).getAttribute('href')).toBe(`${PROFILES}unixer`);

    const gone = within(region).getByRole('link', { name: 'Gail One (BAT)' }).closest('tr')!;
    expect(gone.textContent).toContain('banned, and its login shell still lets it in; still in arbustum, committers');
    const said = region.textContent!.replace(/\s+/g, ' ');
    expect(said).toContain('12 accounts are banned or let in by no login shell');
    expect(said).toContain('finding 6 things');
  });

  it('says each part found nothing, where nothing was found', async () => {
    render(DirectoryConsistency, { api: holding(json(answered({ report: report({ roleGroup: false }) }))) });
    const region = await card();

    expect(await within(region).findByText(/Every project group is a current body's/)).toBeTruthy();
    expect(within(region).getByText(/every project group's people are committers/).textContent).not.toContain(
      'role group'
    );
    expect(within(region).getByText(/LDAP has no role group of committers/)).toBeTruthy();
    expect(within(region).getByText('Each is banned and shut out alike, and in no group.')).toBeTruthy();
    expect(within(region).queryByRole('table')).toBeNull();
  });

  it('keeps the last report under a run that could not finish, and says it is the last', async () => {
    const stale = answered({
      report: report({ noAccount: ['ghost'] }),
      failedAt: '2025-06-19T03:45:00+00:00',
      failure: 'ConnectionError: ldap.apache.org did not answer'
    });
    render(DirectoryConsistency, { api: holding(json(stale)) });
    const region = await card();

    const alert = await within(region).findByText(/could not run: ConnectionError/);
    expect(alert.textContent).toContain('Below is the last that did.');
    expect(within(region).getByText('A committer with no account')).toBeTruthy();
  });

  it("says a refused read in the server's words, and reads again on Retry", async () => {
    const api = holding(
      json({ error: 'only the Secretary or an admin may read what does not hold together in LDAP' }, 403),
      json(answered({ configured: false }))
    );
    render(DirectoryConsistency, { api });
    const region = await card();

    expect(await within(region).findByText(/Could not read what LDAP was checked for/)).toBeTruthy();
    expect(within(region).queryByText('LDAP is not configured')).toBeNull();

    await userEvent.click(within(region).getByRole('button', { name: 'Retry' }));

    expect(await within(region).findByText('LDAP is not configured')).toBeTruthy();
    expect(within(region).queryByText(/Could not read what LDAP was checked for/)).toBeNull();
    expect(api.consistency).toHaveBeenCalledTimes(2);
  });

  it('lets no refusal read before a later Retry cover what that Retry read', async () => {
    let release = () => {};
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        release = () => {
          controller.enqueue(new TextEncoder().encode('only the Secretary or an admin may read this'));
          controller.close();
        };
      }
    });
    const api = holding(
      json({ error: 'refused' }, 403),
      new Response(body, { status: 403 }),
      json(answered({ configured: false }))
    );
    render(DirectoryConsistency, { api });
    const region = await card();
    const retry = await within(region).findByRole('button', { name: 'Retry' });

    // the first Retry is refused, and its refusal is still being read when the second one answers
    await userEvent.click(retry);
    await userEvent.click(retry);
    expect(await within(region).findByText('LDAP is not configured')).toBeTruthy();

    release();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(within(region).queryByText(/Could not read what LDAP was checked for/)).toBeNull();
  });
});
