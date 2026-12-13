import { expect, test } from './support/fixtures';

// The admin pages are Admin's alone: the Tooling PMC and infra root, who keep the tool running and
// read nothing of the directory itself.

test('an admin reaches the server status and the data browser from the sidebar', async ({ page }) => {
  await page.goto('/e2e/login/admin-browser?roles=admin');
  const sidebar = page.getByRole('navigation', { name: 'Main' });

  await sidebar.getByRole('link', { name: 'Server status' }).click();
  await expect(page).toHaveURL(/\/admin\/server-status$/);
  await expect(page.getByTestId('server-status')).toBeVisible();
  // the directory's own health: how far it has got in the roster's changes, what it read, and the daily check
  for (const part of ['roster-changes', 'ldap-reading', 'listeners', 'daily-check']) {
    await expect(page.getByTestId(part)).toBeVisible();
  }
  await page.screenshot({ path: 'screenshots/server-status.png', fullPage: true });

  await sidebar.getByRole('link', { name: 'Data browser' }).click();
  await expect(page).toHaveURL(/\/admin\/data$/);
  // the directory's place in the roster's changes; its audit log names people, and is not browsed
  await expect(page.getByRole('navigation', { name: 'Tables' }).getByRole('link', { name: 'rostercursor' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'directoryaudit' })).toHaveCount(0);

  await page.screenshot({ path: 'screenshots/admin-data.png', fullPage: true });
});

test('a secretary has no server status link, and is refused the admin pages', async ({ page }) => {
  await page.goto('/e2e/login/admin-secretary?roles=secretary');

  await expect(page.getByRole('link', { name: 'Server status' })).toHaveCount(0);
  for (const path of ['/admin/server-status', '/admin/data']) {
    const response = await page.goto(path);
    expect(response?.status()).toBe(403);
  }
});
