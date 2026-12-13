import { expect, test } from './support/fixtures';

// The committer search and a person's page, for anyone signed in. The harness's LDAP holds a few synthetic accounts
// (e2e/serve.py); BAT core answers nowhere, so a standing is one BAT cannot say just now.

test('anyone signed in finds a person by name, and reads their page', async ({ page }) => {
  await page.goto('/e2e/login/people-reader');
  await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'People' }).click();
  await expect(page).toHaveURL(/\/people$/);

  await page.getByLabel('Apache ID or name').fill('orn');
  const found = page.getByRole('list', { name: 'Accounts found' });
  await expect(found.getByRole('link')).toHaveCount(1);
  await expect(found.getByRole('link')).toContainText('Jessica Orn');
  await expect(found.getByRole('link')).toContainText('jorn');
  await page.screenshot({ path: 'screenshots/people-search.png', fullPage: true });

  await found.getByRole('link', { name: /Jessica Orn/ }).click();
  await expect(page).toHaveURL(/\/people\/jorn$/);
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Jessica Orn');
  await expect(page.getByTestId('person-sub')).toContainText('jorn');
  await expect(page.getByTestId('person-standing')).toHaveText('BAT cannot say just now.');
  await expect(page.getByRole('link', { name: 'jorn@example.org' })).toBeVisible();
  const projects = page.getByTestId('person-projects');
  await expect(projects.getByRole('listitem').filter({ hasText: 'whimsy' })).toContainText('Owner');
  await expect(projects.getByRole('listitem').filter({ hasText: 'arbustum' })).not.toContainText('Owner');
  await expect(page.getByTestId('person-services')).toContainText('pmc-chairs');
  // somebody else's record is not this reader's to be pointed at
  await expect(page.getByTestId('person-private')).toHaveCount(0);
  await page.screenshot({ path: 'screenshots/person.png', fullPage: true });
});

test('a search that finds nobody says what it looked at', async ({ page }) => {
  await page.goto('/e2e/login/people-nobody');
  await page.goto('/people');

  await page.getByLabel('Apache ID or name').fill('zzzz');
  await expect(page.getByText('No account matches “zzzz”')).toBeVisible();
});

test('a person is pointed at their own record on BAT, and the Secretary at anybody’s', async ({ page }) => {
  await page.goto('/e2e/login/jorn');
  await page.goto('/people/jorn');
  const own = page.getByTestId('person-private');
  await expect(own).toContainText('Your legal name');
  await expect(own.getByRole('link', { name: 'your BAT profile' })).toHaveAttribute(
    'href',
    'https://agenda.example.org/users/jorn'
  );

  await page.goto('/e2e/login/people-secretary?roles=secretary');
  await page.goto('/people/jorn');
  await expect(page.getByTestId('person-private')).toContainText('Their legal name');
});

test('a uid with no account is not found', async ({ page }) => {
  await page.goto('/e2e/login/people-missing');

  const response = await page.goto('/people/nobody-by-this-uid');
  expect(response?.status()).toBe(404);
});
