import { expect, test } from './support/fixtures';

// The comparison of the public files with Whimsy's, an admin page. The harness configures no Whimsy
// (e2e/e2e-config.yaml), so the page says that nothing is compared: what the comparison finds is held by
// tests/directory/test_public_comparison.py, against a Whimsy on loopback.

test('an admin reaches the comparison with Whimsy from the sidebar', async ({ page }) => {
  await page.goto('/e2e/login/compare-admin?roles=admin');
  await page
    .getByRole('navigation', { name: 'Main' })
    .getByRole('link', { name: 'Comparison with Whimsy' })
    .click();
  await expect(page).toHaveURL(/\/admin\/public-comparison$/);
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Comparison with Whimsy');
  await expect(page.getByTestId('comparison-off')).toContainText('Nothing is compared');
});

test('a secretary has no link to the comparison, and is refused it', async ({ page }) => {
  await page.goto('/e2e/login/compare-secretary?roles=secretary');
  await expect(
    page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Comparison with Whimsy' })
  ).toHaveCount(0);

  const response = await page.goto('/admin/public-comparison');
  expect(response?.status()).toBe(403);
});
