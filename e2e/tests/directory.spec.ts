import { expect, test } from './support/fixtures';

// The directory on the home page: what has changed in LDAP, how it compares with the roster, and what does not hold
// together in it. The harness has no LDAP, so nothing has changed and nothing has run: what this walks is the three
// answers to "why is there nothing here", who is shown names, and the flow of settling a change, with the server's
// answers stubbed where a harness without LDAP cannot give them. The rows themselves are the component tests'
// (DirectoryAudit.component.test.ts, DirectoryConsistency.component.test.ts) and the server's
// (tests/directory/test_directory_audit.py, tests/directory/test_directory_consistency.py).

// what /api/directory/people answers where LDAP has been read; the harness has none, and answers 503
const PEOPLE = [
  { uid: 'jorn', name: 'Jessica Orn', mail: 'jorn@example.org' },
  { uid: 'dir-secretary', name: 'Đồng Lễ', mail: 'dle@example.org' }
];

const sneaky = (settled: boolean) => ({
  id: 7,
  at: '2025-03-20T03:00:00+00:00',
  entry: 'cn=pmc-chairs,ou=groups,ou=services,dc=apache,dc=org',
  attribute: 'member',
  change: 'added',
  value: 'sneaky',
  before: null,
  by: 'jorn',
  rosterChange: null,
  unexpected: true,
  settledHow: settled ? 'kept' : null,
  settledBy: settled ? 'dir-secretary' : null
});

test('the Secretary finds the directory at home, and each empty card says what would fill it', async ({ page }) => {
  await page.goto('/e2e/login/dir-empty?roles=secretary');

  await expect(page.getByRole('heading', { level: 1, name: 'Directory' })).toBeVisible();
  const unexpected = page.getByRole('region', { name: 'Changed in LDAP round the roster' });
  await expect(unexpected.getByText('Nothing recorded to settle')).toBeVisible();
  // the harness has no LDAP, and says so rather than that it compares it every night
  await expect(page.getByRole('region', { name: 'Compared with the roster' })).toContainText('LDAP is not configured');
  await expect(page.getByRole('region', { name: 'Every change' })).toContainText('No changes recorded');
  await expect(page.getByRole('region', { name: 'Checked within LDAP' })).toContainText('LDAP is not configured');
  await page.screenshot({ path: 'screenshots/directory.png', fullPage: true });
});

test('the Secretary keeps a change made round the roster, and the log says who kept it, by name', async ({ page }) => {
  let settled = false;
  await page.route('**/api/directory/people', (route) => route.fulfill({ json: PEOPLE }));
  await page.route('**/api/directory/audit**', (route) => {
    if (route.request().method() === 'POST') {
      settled = true;
      return route.fulfill({ json: { id: 7, settledHow: 'kept', settledBy: 'dir-secretary' } });
    }
    const unexpected = new URL(route.request().url()).searchParams.get('unexpected') === 'true';
    return route.fulfill({ json: unexpected && settled ? [] : [sneaky(settled)] });
  });
  await page.goto('/e2e/login/dir-secretary?roles=secretary');

  const round = page.getByRole('region', { name: 'Changed in LDAP round the roster' });
  // named, and linked to the profile in BAT, which the link says it leaves for
  const who = round.getByRole('link', { name: 'Jessica Orn (BAT)' });
  await expect(who).toHaveAttribute('href', 'https://agenda.example.org/users/jorn');
  await expect(
    round.getByRole('button', { name: 'Undo in LDAP: take sneaky off cn=pmc-chairs as a member' })
  ).toBeVisible();
  await page.screenshot({ path: 'screenshots/directory-settle.png', fullPage: true });
  await round.getByRole('button', { name: 'Keep: sneaky added as a member' }).click();

  await expect(page.getByText('Kept: sneaky added as a member.')).toBeVisible();
  await expect(round.getByText('Nothing recorded to settle')).toBeVisible();
  await expect(page.getByRole('region', { name: 'Every change' }).getByText(/^kept by/)).toHaveText(/kept by\s+Đồng Lễ/);
});

test('an admin reads the audit log by uid, and the page asks for nobody’s name', async ({ page }) => {
  const asked: string[] = [];
  page.on('request', (request) => asked.push(new URL(request.url()).pathname));
  await page.route('**/api/directory/audit**', (route) => route.fulfill({ json: [sneaky(false)] }));
  await page.goto('/e2e/login/dir-admin?roles=admin');

  const round = page.getByRole('region', { name: 'Changed in LDAP round the roster' });
  await expect(round.getByRole('link', { name: 'jorn (BAT)' })).toBeVisible();
  await expect(page.getByRole('region', { name: 'Checked within LDAP' })).toContainText('LDAP is not configured');
  expect(asked).not.toContain('/api/directory/people');
  expect(asked).toContain('/api/directory/comparison');
});

test('a report stubbed in names its people', async ({ page }) => {
  await page.route('**/api/directory/people', (route) => route.fulfill({ json: PEOPLE }));
  // a report as a directory with LDAP would answer it
  await page.route('**/api/directory/consistency', (route) =>
    route.fulfill({
      json: {
        configured: true,
        report: {
          checkedAt: '2025-03-20T03:45:00+00:00',
          noBody: [{ group: 'arbustum', was: 'ended', name: 'Arbustum', now: null }],
          outside: [{ group: 'whimsy', uids: ['jorn'] }],
          notCommitters: [],
          noAccount: ['ghost'],
          roleGroup: true,
          roleOnly: [],
          unixOnly: [],
          closed: [
            { uid: 'dir-secretary', bannedAs: null, shell: '/usr/sbin/nologin', banned: false, noLogin: true, groups: ['board'] }
          ],
          closedCount: 3
        },
        failedAt: null,
        failure: null
      }
    })
  );
  await page.goto('/e2e/login/dir-report?roles=secretary');

  const checked = page.getByRole('region', { name: 'Checked within LDAP' });
  await expect(checked.getByRole('row').filter({ hasText: 'cn=arbustum' })).toContainText('Arbustum, which ended');
  const outside = checked.getByRole('row').filter({ hasText: 'cn=whimsy' });
  await expect(outside.getByRole('link', { name: 'Jessica Orn (BAT)' })).toHaveAttribute('href', 'https://agenda.example.org/users/jorn');
  const closed = checked.getByRole('row').filter({ hasText: '/usr/sbin/nologin' });
  await expect(closed.getByRole('link', { name: 'Đồng Lễ (BAT)' })).toBeVisible();
  await expect(closed).toContainText('its login shell lets nobody in, and it is not banned; still in board');
  await checked.scrollIntoViewIfNeeded();
  await checked.screenshot({ path: 'screenshots/directory-consistency.png' });
});

test('somebody with no role is shown neither card, and refused what they read', async ({ page }) => {
  await page.goto('/e2e/login/dir-nobody');

  await expect(page.getByTestId('no-access')).toBeVisible();
  await expect(page.getByRole('region', { name: 'Every change' })).toHaveCount(0);
  for (const path of ['/api/directory/audit', '/api/directory/consistency', '/api/directory/people']) {
    expect((await page.request.get(path)).status(), path).toBe(403);
  }
});
