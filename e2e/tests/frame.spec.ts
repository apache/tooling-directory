import { expect, test } from './support/fixtures';

// The page frame BAT has (design book chapter 12 and 18): a sidebar that narrows to a rail at large
// widths and remembers it, and a drawer behind a menu button below them.

test('the sidebar narrows to a rail, and stays narrow on every page', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto('/e2e/login/frame-admin?roles=admin');

  const sidebar = page.getByRole('navigation', { name: 'Main' });
  await expect(sidebar.getByRole('link', { name: 'Home' })).toHaveAttribute('aria-current', 'page');
  await expect(sidebar.getByText('Administration')).toBeVisible();
  await page.screenshot({ path: 'screenshots/frame-desktop.png', fullPage: true });

  // narrowed on a page below /admin, so that a cookie scoped to that path would not reach Home
  await sidebar.getByRole('link', { name: 'Server status' }).click();
  await expect(page).toHaveURL(/\/admin\/server-status$/);
  await sidebar.getByRole('button', { name: 'Narrow the sidebar' }).click();
  await expect(sidebar).toHaveClass(/\bcollapsed\b/);
  // the labels fade rather than leave, so the rail is what is visible: a link's icon alone
  await expect(sidebar.getByText('Administration')).toBeHidden();
  await expect(sidebar.getByRole('button', { name: 'Widen the sidebar' })).toBeVisible();

  await sidebar.getByRole('link', { name: 'Home' }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByRole('navigation', { name: 'Main' })).toHaveClass(/\bcollapsed\b/);
  await expect(page.getByRole('button', { name: 'Widen the sidebar' })).toBeVisible();

  // the rail is a choice for a wide screen: on a phone the same reader's drawer has its words
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole('button', { name: 'Menu' }).click();
  await expect(sidebar.getByRole('link', { name: 'Sign out' })).toBeVisible();
  await expect(sidebar.getByText('Administration')).toBeVisible();
});

test('on a phone the sidebar is a drawer behind the menu button', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/e2e/login/frame-phone?roles=secretary');

  const sidebar = page.getByRole('navigation', { name: 'Main' });
  const menu = page.getByRole('button', { name: 'Menu' });
  await expect(menu).toHaveAttribute('aria-expanded', 'false');
  await expect(sidebar).not.toBeInViewport();
  // the drawer covers the page rather than standing beside it: the column starts at the edge
  expect((await page.locator('.main-container').boundingBox())?.x).toBe(0);
  // closed, its links are no stops for the keyboard: the first stop is the menu button
  await page.keyboard.press('Tab');
  await expect(menu).toBeFocused();
  await page.screenshot({ path: 'screenshots/frame-phone.png' });

  await menu.click();
  await expect(menu).toHaveAttribute('aria-expanded', 'true');
  await expect(sidebar).toBeInViewport();
  await expect(sidebar.getByRole('link', { name: 'Home' })).toBeFocused();
  await expect(sidebar.getByRole('link', { name: 'Documentation' })).toBeVisible();
  // the drawer slides in over --bat-move: take the picture once it is there
  await expect(sidebar).toHaveCSS('transform', 'none');
  await page.screenshot({ path: 'screenshots/frame-phone-drawer.png' });

  await page.keyboard.press('Escape');
  await expect(menu).toHaveAttribute('aria-expanded', 'false');
  await expect(menu).toBeFocused();
  await expect(sidebar).not.toBeInViewport();

  // and with the drawer closed, Escape anywhere on the page leaves the focus where it is
  const brand = page.locator('.bat-drawer-brand');
  await brand.focus();
  await page.keyboard.press('Escape');
  await expect(brand).toBeFocused();
});

test('the page behind an open drawer is out of reach, and comes back as it closes', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/e2e/login/frame-inert?roles=secretary');
  const column = page.locator('.main-container');
  // a link of the page, and whether it can take the focus
  const focusable = () =>
    page.evaluate(() => {
      const link = document.querySelector<HTMLElement>('.main-container a[href]')!;
      link.focus();
      return document.activeElement === link;
    });

  await page.getByRole('button', { name: 'Menu' }).click();
  await expect(column).toHaveAttribute('inert', '');
  expect(await focusable()).toBe(false);

  await page.locator('.bat-backdrop').click({ position: { x: 360, y: 400 } });
  await expect(column).not.toHaveAttribute('inert', '');
  expect(await focusable()).toBe(true);
});

test('a drawer open as the window widens past the breakpoint closes, and the page is usable', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/e2e/login/frame-widen?roles=secretary');
  await page.getByRole('button', { name: 'Menu' }).click();
  await expect(page.locator('.main-container')).toHaveAttribute('inert', '');

  await page.setViewportSize({ width: 1280, height: 800 });

  await expect(page.locator('.bat-backdrop')).toBeHidden();
  await expect(page.locator('.main-container')).not.toHaveAttribute('inert', '');
});

test('the frame takes the dark palette the machine asks for', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto('/e2e/login/frame-dark?roles=admin');

  await expect(page.locator('html')).toHaveAttribute('data-bs-theme', 'dark');
  // --bat-paper in the dark theme, #141219: the token reached the page, not Bootstrap's own dark grey
  await expect(page.locator('.main-container')).toHaveCSS('background-color', 'rgb(20, 18, 25)');
  await page.screenshot({ path: 'screenshots/frame-dark.png', fullPage: true });
});

test('Escape in a dialog closes the dialog, and leaves a drawer that was opened under it', async ({ page }) => {
  // a change to settle, so the page has a dialog to open: nothing has changed in the harness's LDAP
  const row = {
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
    settledHow: null,
    settledBy: null
  };
  await page.route('**/api/directory/audit**', (route) => route.fulfill({ json: [row] }));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/e2e/login/frame-dialog?roles=secretary');

  await page.getByRole('button', { name: /^Undo in LDAP/ }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  // the dialog keeps no focus inside it, so the keyboard can reach the menu button behind it and open the drawer
  await page.locator('.bat-menu-btn').focus();
  await page.keyboard.press('Enter');
  await expect(page.locator('body')).toHaveClass(/\bbat-drawer-open\b/);

  // the dialog hears Escape once it has finished opening; until then a press must close nothing
  await expect(async () => {
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden({ timeout: 300 });
  }).toPass({ timeout: 5_000 });
  await expect(page.locator('body')).toHaveClass(/\bbat-drawer-open\b/);
});

// The footer states the build (app/version.py): read from git, its version links the commit it names in this
// repository. The suite's own container copies the tree without .git, and there it is "undefined", with no link
// that would 404.
test('the footer states the version of the build, linked to its commit where there is one', async ({ page }) => {
  await page.goto('/');

  const version = page.locator('footer #service-version');
  const text = (await version.textContent())?.trim() ?? '';
  if (text === 'undefined') {
    await expect(version.getByRole('link')).toHaveCount(0);
  } else {
    expect(text, 'a version read from git').toMatch(/^v\d+\.\d+\.\d+(?:\.dev\d+-[0-9a-f]+)?(?:\+dirty)?$/);
    // a version between tags names its commit; one at a tag does not, and links whichever commit it is
    const named = /\.dev\d+-([0-9a-f]+)/.exec(text)?.[1];
    await expect(version.getByRole('link', { name: text })).toHaveAttribute(
      'href',
      named
        ? `https://github.com/apache/tooling-directory/commit/${named}`
        : /^https:\/\/github\.com\/apache\/tooling-directory\/commit\/[0-9a-f]+$/,
    );
  }
  await page.locator('footer').screenshot({ path: 'screenshots/footer-version.png' });
});
