import { expect, test } from './support/fixtures';

// The page of the public files, for anyone signed in. The harness's LDAP holds a unix group, an auth group, service
// and project groups and a few accounts (e2e/serve.py), and the files are built from it as the app starts. The roster
// and Secretary records answer nowhere, so the projects and people files are not built.

const GROUPS = 'public-file-public_ldap_groups.json';

test('anyone signed in finds the public files, and reads one that is built', async ({ page }) => {
  await page.goto('/e2e/login/files-reader');
  await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Public files' }).click();
  await expect(page).toHaveURL(/\/public-files$/);
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Public files');

  // the first build runs once the app serves: a page drawn before it ends shows nothing built, and is drawn again
  await expect
    .poll(async () => {
      await page.reload();
      return page.getByTestId(GROUPS).textContent();
    })
    .toMatch(/UTC/);

  const files = page.getByTestId('public-files');
  await expect(files.getByRole('row')).toHaveCount(6);
  const groups = page.getByTestId(GROUPS);
  await expect(groups.locator('time').first()).toHaveAttribute('datetime', /^\d{4}-\d{2}-\d{2}T/);
  await expect(groups.getByTestId('public-file-built')).toContainText('Built');
  await expect(groups).toContainText(/\d+ kB/);
  await expect(page.getByTestId('public-file-public_ldap_people.json')).toContainText('Not built');
  await page.screenshot({ path: 'screenshots/public-files.png', fullPage: true });

  const served = await page.request.get(
    (await groups.getByRole('link', { name: /public_ldap_groups\.json/ }).getAttribute('href')) ?? ''
  );
  expect(served.status()).toBe(200);
  expect(served.headers()['access-control-allow-origin']).toBe('*');
  const body = await served.json();
  expect(body.groups.committers.roster.length).toBeGreaterThan(0);
});

test('on a phone the change and the size of each file are in view', async ({ page }) => {
  await page.setViewportSize({ width: 400, height: 800 });
  await page.goto('/e2e/login/files-phone');
  await expect
    .poll(async () => {
      await page.goto('/public-files');
      return page.getByTestId(GROUPS).textContent();
    })
    .toMatch(/UTC/);

  // the description drops below 768 px (design book chapter 18), and nothing scrolls sideways
  await expect(page.getByRole('columnheader', { name: 'Lists' })).toBeHidden();
  const wrapper = page.getByTestId('public-files').locator('..');
  expect(await wrapper.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true);
  const size = page.getByTestId(GROUPS).getByRole('cell').last();
  const box = await size.boundingBox();
  expect(box && box.x + box.width).toBeLessThanOrEqual(400);
  await page.screenshot({ path: 'screenshots/public-files-phone.png', fullPage: true });
});
