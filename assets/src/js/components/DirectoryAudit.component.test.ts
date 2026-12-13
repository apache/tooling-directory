import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';

import DirectoryAudit from '@/js/components/DirectoryAudit.svelte';
import type { AuditRow, Comparison, DirectoryApi } from '@/js/libs/directory-audit';

// The Secretary's page on LDAP. Which changes are unexpected, and what the comparison finds, are the
// server's (tests/directory/test_directory_audit.py); what is asked here is that the page puts the unexpected
// ones on their own, says who made each change, and says when the comparison last ran or that it has
// not.

const BOARD = 'cn=board,ou=groups,ou=services,dc=apache,dc=org';

let rowIds = 0;
const row = (overrides: Partial<AuditRow>): AuditRow => ({
  id: ++rowIds,
  at: '2025-06-18T03:45:00+00:00',
  entry: BOARD,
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

const NAMES: Record<string, string> = { humbedooh: 'Daniel Gruno', dle: 'Đồng Lễ' };
const names = () => vi.fn(async () => NAMES);
const PROFILES = 'https://agenda.example.org/users/';

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

const compared = (overrides: Partial<Comparison> = {}): Comparison => ({
  configured: true,
  checkedAt: null,
  differences: [],
  failedAt: null,
  failure: null,
  ...overrides
});

const holding = (rows: AuditRow[], comparison: Comparison = compared()) => {
  // settling takes the row off the list of what is still to settle, as the server does
  const settle = (how: string) =>
    vi.fn(async (id: number) => {
      rows = rows.map((r) => (r.id === id ? { ...r, settledHow: how, settledBy: 'dle' } : r));
      return json({ id, settledHow: how, settledBy: 'dle' });
    });
  const api = {
    audit: vi.fn(async (unexpected: boolean) =>
      json(unexpected ? rows.filter((r) => r.unexpected && r.settledHow === null) : rows)
    ),
    comparison: vi.fn(async () => json(comparison)),
    undo: settle('undone'),
    keep: settle('kept')
  } satisfies DirectoryApi;
  return api;
};

afterEach(() => vi.restoreAllMocks());

describe("the directory's audit page", () => {
  it('puts what was changed round the roster on its own, with who changed it', async () => {
    render(DirectoryAudit, {
      api: holding([
        row({ value: 'bt', change: 'removed', by: 'humbedooh', unexpected: true }),
        row({ by: 'directory', rosterChange: 7 })
      ]),
      names: names(),
      profiles: PROFILES
    });

    const unexpected = await screen.findByRole('region', { name: 'Changed in LDAP round the roster' });
    const changed = within(unexpected).getByText('bt removed as a member').closest('tr')!;
    // the profile is BAT's, so the link leaves this tool and says so
    const who = within(changed).getByRole('link', { name: 'Daniel Gruno (BAT)' });
    expect([who.getAttribute('href'), who.getAttribute('rel')]).toEqual([`${PROFILES}humbedooh`, 'noopener']);
    // the outward arrow is what says it on screen (chapter 09)
    expect(who.querySelector('.bi-box-arrow-up-right')).not.toBeNull();
    expect(within(changed).getByText('cn=board').getAttribute('title')).toBe(BOARD);
    expect(within(unexpected).queryByText('jorn added as a member')).toBeNull();

    const every = screen.getByRole('region', { name: 'Every change' });
    const own = within(every).getByText('jorn added as a member').closest('tr')!;
    expect(within(own).getByText('The directory')).toBeTruthy();
  });

  it('shows the uid where it has no name, and links nobody where it has no profiles to link to', async () => {
    // as an admin's page is drawn: names are the Secretary's alone
    render(DirectoryAudit, { api: holding([row({ value: 'bt', by: 'humbedooh', unexpected: true })]) });

    const unexpected = await screen.findByRole('region', { name: 'Changed in LDAP round the roster' });
    const changed = within(unexpected).getByText('bt added as a member').closest('tr')!;
    expect(within(changed).getByText('humbedooh')).toBeTruthy();
    expect(within(changed).queryByRole('link')).toBeNull();
    expect(within(changed).queryByText('Daniel Gruno')).toBeNull();
  });

  it('says when nothing was changed round the roster, and that the comparison has not run yet', async () => {
    render(DirectoryAudit, { api: holding([]) });

    expect(await screen.findByText('Nothing recorded to settle')).toBeTruthy();
    expect(screen.getByText('Not compared since the directory started')).toBeTruthy();
    expect(screen.getByText('No changes recorded')).toBeTruthy();
  });

  it('lists what the last comparison found', async () => {
    render(DirectoryAudit, {
      api: holding(
        [],
        compared({
          checkedAt: '2025-06-18T03:45:00+00:00',
          differences: [`${BOARD}: missing jorn`]
        })
      )
    });

    const comparison = await screen.findByRole('region', { name: 'Compared with the roster' });
    expect(within(comparison).getByText(`${BOARD}: missing jorn`)).toBeTruthy();
    expect(within(comparison).getByText(/It reports and changes nothing/)).toBeTruthy();
  });

  it('says that a comparison failed since the last that ran, rather than show that one as current', async () => {
    render(DirectoryAudit, {
      api: holding(
        [],
        compared({
          checkedAt: '2025-06-18T03:45:00+00:00',
          failedAt: '2025-06-19T03:45:00+00:00',
          failure: 'ConnectionError: ldap.apache.org did not answer'
        })
      )
    });

    const comparison = await screen.findByRole('region', { name: 'Compared with the roster' });
    expect(within(comparison).getByText(/could not run: ConnectionError: ldap.apache.org did not answer/)).toBeTruthy();
    expect(within(comparison).getByText(/Below is the last that did/)).toBeTruthy();
    expect(within(comparison).getByText(/LDAP holds what the roster says/)).toBeTruthy();
  });

  it('says that a comparison failed where none has run, and not that none was tried', async () => {
    render(DirectoryAudit, {
      api: holding([], compared({ failedAt: '2025-06-19T03:45:00+00:00', failure: 'ConnectionError: refused' }))
    });

    const comparison = await screen.findByRole('region', { name: 'Compared with the roster' });
    expect(within(comparison).getByText(/None has run since the directory started/)).toBeTruthy();
    expect(within(comparison).queryByText('Not compared since the directory started')).toBeNull();
  });

  it('says there is no LDAP where there is none, rather than that it is compared every night', async () => {
    render(DirectoryAudit, { api: holding([], compared({ configured: false })) });

    const comparison = await screen.findByRole('region', { name: 'Compared with the roster' });
    expect(within(comparison).getByText('LDAP is not configured')).toBeTruthy();
    expect(within(comparison).queryByText(/every night/)).toBeNull();
  });

  it('says what failed when the first read does, and reads again on Retry', async () => {
    const api = holding([row({ unexpected: true, by: 'humbedooh' })]);
    api.audit.mockResolvedValueOnce(
      new Response("403 Forbidden: only the secretary or an admin may read the directory's audit log", { status: 403 })
    );
    render(DirectoryAudit, { api });

    expect(
      await screen.findByText(
        "Could not read the directory's audit log: only the secretary or an admin may read the directory's audit log"
      )
    ).toBeTruthy();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Retry' }));

    expect(await screen.findByRole('region', { name: 'Changed in LDAP round the roster' })).toBeTruthy();
    expect(screen.queryByText(/Could not read/)).toBeNull();
  });
});

describe('settling what was changed in LDAP round the roster', () => {
  const sneaky = () =>
    row({
      entry: 'cn=pmc-chairs,ou=groups,ou=services,dc=apache,dc=org',
      value: 'sneaky',
      by: 'humbedooh',
      unexpected: true
    });

  it('puts LDAP back after asking, says so, and leaves the change in the log as undone', async () => {
    const changed = sneaky();
    const api = holding([changed]);
    render(DirectoryAudit, { api, names: names() });
    const user = userEvent.setup();

    await user.click(
      await screen.findByRole('button', { name: 'Undo in LDAP: take sneaky off cn=pmc-chairs as a member' })
    );
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/will take sneaky off cn=pmc-chairs as a member/)).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Put it back' }));

    expect(await screen.findByText('Put back: take sneaky off cn=pmc-chairs as a member.')).toBeTruthy();
    expect(api.undo).toHaveBeenCalledWith(changed.id);
    expect(screen.getByText('Nothing recorded to settle')).toBeTruthy();
    const logged = screen.getByRole('region', { name: 'Every change' });
    expect(
      within(logged)
        .getByText(/^undone by/)
        .textContent?.replace(/\s+/g, ' ')
        .trim()
    ).toBe('undone by Đồng Lễ');
  });

  it('keeps a change without asking, since LDAP is not touched', async () => {
    const changed = sneaky();
    const api = holding([changed]);
    render(DirectoryAudit, { api });

    await userEvent.setup().click(await screen.findByRole('button', { name: 'Keep: sneaky added as a member' }));

    expect(await screen.findByText('Kept: sneaky added as a member.')).toBeTruthy();
    expect(api.keep).toHaveBeenCalledWith(changed.id);
    expect(api.undo).not.toHaveBeenCalled();
  });

  it('says in the dialog why LDAP could not be put back, and keeps the change to settle', async () => {
    const api = holding([sneaky()]);
    api.undo.mockResolvedValueOnce(new Response('503 Service Unavailable: LDAP could not be written', { status: 503 }));
    render(DirectoryAudit, { api });
    const user = userEvent.setup();

    await user.click(await screen.findByRole('button', { name: /^Undo in LDAP/ }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Put it back' }));

    expect(
      await within(dialog).findByText('Could not settle sneaky added as a member: LDAP could not be written')
    ).toBeTruthy();
    expect(screen.getByRole('button', { name: /^Keep/ })).toBeTruthy();
  });

  it('closes the dialog on a refusal, which asking again would only repeat, and says it on the page', async () => {
    const api = holding([sneaky()]);
    api.undo.mockResolvedValueOnce(
      new Response('409 Conflict: the roster has sneaky there, so its next write would put them back', { status: 409 })
    );
    render(DirectoryAudit, { api });
    const user = userEvent.setup();

    await user.click(await screen.findByRole('button', { name: /^Undo in LDAP/ }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Put it back' }));

    expect(
      await screen.findByText(/Could not settle sneaky added as a member: the roster has sneaky there/)
    ).toBeTruthy();
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('offers a settled change no more, even where the page cannot be read again after it', async () => {
    const api = holding([sneaky()]);
    render(DirectoryAudit, { api });
    const keep = await screen.findByRole('button', { name: 'Keep: sneaky added as a member' });
    api.comparison.mockResolvedValueOnce(new Response('503 Service Unavailable: busy', { status: 503 }));

    await userEvent.setup().click(keep);

    expect(await screen.findByText('Kept: sneaky added as a member.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^Keep/ })).toBeNull();
  });
});

describe('reads that overlap', () => {
  it('never shows a read that a newer one overtook', async () => {
    const api = holding([], compared({ checkedAt: '2025-06-18T03:45:00+00:00', differences: ['NEW difference'] }));
    let releaseOld: () => void = () => undefined;
    api.comparison
      .mockResolvedValueOnce(new Response('503 Service Unavailable: busy', { status: 503 }))
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            releaseOld = () =>
              resolve(json(compared({ checkedAt: '2025-06-17T03:45:00+00:00', differences: ['OLD difference'] })));
          })
      );
    const { container } = render(DirectoryAudit, { api });
    const user = userEvent.setup();

    await user.click(await screen.findByRole('button', { name: 'Retry' }));
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    await screen.findByText('NEW difference');
    const shown: string[] = [];
    new MutationObserver(() => shown.push(container.textContent ?? '')).observe(container, {
      subtree: true,
      childList: true,
      characterData: true
    });
    releaseOld();
    // the overtaken answer, released after the newer one was drawn, has done whatever it does by then
    await new Promise((settle) => setTimeout(settle, 50));

    expect(shown.some((text) => text.includes('OLD difference'))).toBe(false);
  });

  it('lets no refusal still being read cover what a later read drew', async () => {
    const api = holding([], compared({ checkedAt: '2025-06-18T03:45:00+00:00', differences: ['NEW difference'] }));
    let release = () => {};
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        release = () => {
          controller.enqueue(new TextEncoder().encode('503 Service Unavailable: busy'));
          controller.close();
        };
      }
    });
    api.comparison
      .mockResolvedValueOnce(new Response('503 Service Unavailable: busy', { status: 503 }))
      .mockResolvedValueOnce(new Response(body, { status: 503 }));
    render(DirectoryAudit, { api });
    const user = userEvent.setup();

    // the first Retry is refused, and its refusal is still being read when the second one answers
    await user.click(await screen.findByRole('button', { name: 'Retry' }));
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    await screen.findByText('NEW difference');

    release();
    await new Promise((settle) => setTimeout(settle, 20));
    expect(screen.queryByText(/Could not read the directory's audit log/)).toBeNull();
  });

  it('never shows the names of a read overtaken while it waited for them', async () => {
    const api = holding([row({ value: 'bt', by: 'humbedooh', unexpected: true })]);
    api.comparison.mockResolvedValueOnce(new Response('503 Service Unavailable: busy', { status: 503 }));
    let releaseOld: () => void = () => undefined;
    const names = vi
      .fn<() => Promise<Record<string, string>>>()
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            releaseOld = () => resolve({ humbedooh: 'OLD NAME' });
          })
      )
      .mockResolvedValue(NAMES);
    render(DirectoryAudit, { api, names });
    const user = userEvent.setup();

    // the first Retry waits on its names; the second, read after it, is drawn first
    await user.click(await screen.findByRole('button', { name: 'Retry' }));
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    expect((await screen.findAllByText('Daniel Gruno')).length).toBeGreaterThan(0);

    releaseOld();
    await new Promise((settle) => setTimeout(settle, 20));
    expect(screen.queryByText('OLD NAME')).toBeNull();
  });
});
