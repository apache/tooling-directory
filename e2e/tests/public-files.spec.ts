import { expect, test } from './support/fixtures';

// The page of the public files, for anyone signed in. The harness's LDAP holds a unix group, an auth group, service
// and project groups and a few accounts (e2e/serve.py), and the files are built from it as the app starts. The roster
// and Secretary records answer nowhere, so the projects and people files are not built.

test('anyone signed in finds the public files, and reads one that is built', async ({ page }) => {
  await page.goto('/e2e/login/files-reader');
  await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Public files' }).click();
  await expect(page).toHaveURL(/\/public-files$/);
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Public files');

  const files = page.getByTestId('public-files');
  await expect(files.getByRole('row')).toHaveCount(6);
  const groups = page.getByTestId('public-file-public_ldap_groups.json');
  await expect(groups).toContainText(/\d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC/);
  await expect(groups).toContainText(/\d+ kB/);
  await expect(page.getByTestId('public-file-public_ldap_people.json')).toContainText('Not built yet');
  await page.screenshot({ path: 'screenshots/public-files.png', fullPage: true });

  const served = await page.request.get(
    (await groups.getByRole('link', { name: 'public_ldap_groups.json' }).getAttribute('href')) ?? ''
  );
  expect(served.status()).toBe(200);
  expect(served.headers()['access-control-allow-origin']).toBe('*');
  const body = await served.json();
  expect(body.groups.committers.roster.length).toBeGreaterThan(0);
});
