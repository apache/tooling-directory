import { expect, test } from './support/fixtures';

// The pages and the API ask one source of roles, so what the test login grants opens both: a page that
// fetches from /api/directory works in this suite as it does for the real Secretary.

test("a secretary's session reads the API's Secretary routes", async ({ page }) => {
  await page.goto('/e2e/login/api-secretary?roles=secretary');

  const answer = await page.request.get('/api/directory/comparison');
  expect(answer.status()).toBe(200);
});

test('a session with no role is refused them', async ({ page }) => {
  await page.goto('/e2e/login/api-nobody');

  const answer = await page.request.get('/api/directory/comparison');
  expect(answer.status()).toBe(403);
});
