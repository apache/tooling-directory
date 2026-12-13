import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';

import PeopleSearch from '@/js/components/PeopleSearch.svelte';
import type { Found, SearchApi } from '@/js/libs/people-search';

// The committer search's island. What matches is the server's (tests/directory/test_people_search.py); what is
// asked here is that the page draws what the newest search found, as person blocks linking to each page, and says
// what it did not find.

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

const PEOPLE: Found[] = [
  { uid: 'jorn', name: 'Jessica Orn' },
  { uid: 'bob', name: null }
];

const answering = (found: Found[] = PEOPLE) => {
  const api = { search: vi.fn(async (_term: string) => json(found)) } satisfies SearchApi;
  return api;
};

const type = async (text: string) => {
  const user = userEvent.setup();
  await user.type(screen.getByLabelText('Apache ID or name'), text);
};

afterEach(() => vi.restoreAllMocks());

describe('the committer search', () => {
  it('draws each account found as a person block linking to its page', async () => {
    render(PeopleSearch, { api: answering(), pause: 0 });

    await type('or');

    const found = await screen.findByRole('list', { name: 'Accounts found' });
    const jorn = within(found).getByRole('link', { name: /Jessica Orn/ });
    expect(jorn.getAttribute('href')).toBe('/people/jorn');
    expect(jorn.textContent).toContain('jorn');
    // a uid with no public name is shown as itself
    expect(within(found).getByRole('link', { name: /bob/ }).getAttribute('href')).toBe('/people/bob');
    expect(screen.getByRole('status').textContent).toContain('2 accounts found for or');
  });

  it('asks nothing for one letter', async () => {
    const api = answering();
    render(PeopleSearch, { api, pause: 0 });

    await type('j');
    await new Promise((settle) => setTimeout(settle, 20));

    expect(api.search).not.toHaveBeenCalled();
    expect(screen.queryByRole('list', { name: 'Accounts found' })).toBeNull();
  });

  it('says it found nobody, and what it looked at, and offers to start again', async () => {
    render(PeopleSearch, { api: answering([]), pause: 0 });

    await type('zzzz');
    expect(await screen.findByText('No account matches “zzzz”')).toBeTruthy();

    await userEvent.setup().click(screen.getByRole('button', { name: 'Clear the search' }));
    const field = screen.getByLabelText('Apache ID or name') as HTMLInputElement;
    expect(field.value).toBe('');
    expect(document.activeElement).toBe(field);
    expect(screen.queryByText(/No account matches/)).toBeNull();
  });

  it('names the term it searched, and not one typed since that is still on its way', async () => {
    const api = {
      search: vi.fn(async (term: string) =>
        term === 'xyzq' ? json([]) : new Promise<Response>(() => undefined)
      )
    } satisfies SearchApi;
    render(PeopleSearch, { api, pause: 0 });

    await type('xyzq');
    await screen.findByText('No account matches “xyzq”');
    await userEvent.setup().type(screen.getByLabelText('Apache ID or name'), '{Backspace}');
    await vi.waitFor(() => expect(api.search).toHaveBeenCalledWith('xyz'));

    expect(screen.queryByText('No account matches “xyz”')).toBeNull();
  });

  it('says a full page is a first page, to be narrowed', async () => {
    const many = Array.from({ length: 50 }, (_, n) => ({ uid: `user${n}`, name: null }));
    render(PeopleSearch, { api: answering(many), pause: 0 });

    await type('user');

    expect(await screen.findByText(/The first 50 accounts found/)).toBeTruthy();
  });

  it("says a refusal in the server's words, and searches again on Retry", async () => {
    const api = answering();
    api.search.mockResolvedValueOnce(
      new Response('503 Service Unavailable: the directory has not read LDAP yet', { status: 503 })
    );
    render(PeopleSearch, { api, pause: 0 });

    await type('or');

    expect(
      await screen.findByText('The directory cannot search just now: the directory has not read LDAP yet')
    ).toBeTruthy();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('list', { name: 'Accounts found' })).toBeTruthy();
    expect(screen.queryByText(/cannot search just now/)).toBeNull();
  });

  it('never draws what an earlier term found over what the term in the field found', async () => {
    let releaseOld: () => void = () => undefined;
    const api = {
      search: vi.fn(async (term: string) => {
        if (term === 'jo') {
          // the first term's answer, held until after the second's is drawn
          return new Promise<Response>((resolve) => {
            releaseOld = () => resolve(json([{ uid: 'old', name: 'OLD ANSWER' }]));
          });
        }
        return json([{ uid: 'jorn', name: 'Jessica Orn' }]);
      })
    } satisfies SearchApi;
    render(PeopleSearch, { api, pause: 0 });

    await type('jo');
    await vi.waitFor(() => expect(api.search).toHaveBeenCalledWith('jo'));
    await type('r');
    await screen.findByRole('link', { name: /Jessica Orn/ });

    releaseOld();
    await new Promise((settle) => setTimeout(settle, 20));

    expect(screen.queryByText('OLD ANSWER')).toBeNull();
  });

  it('lets no refusal still being read cover what the term in the field found', async () => {
    let release = () => {};
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        release = () => {
          controller.enqueue(new TextEncoder().encode('503 Service Unavailable: busy'));
          controller.close();
        };
      }
    });
    const api = {
      search: vi.fn(async (term: string) =>
        term === 'jo' ? new Response(body, { status: 503 }) : json([{ uid: 'jorn', name: 'Jessica Orn' }])
      )
    } satisfies SearchApi;
    render(PeopleSearch, { api, pause: 0 });

    await type('jo');
    await vi.waitFor(() => expect(api.search).toHaveBeenCalledWith('jo'));
    await type('r');
    await screen.findByRole('link', { name: /Jessica Orn/ });

    release();
    await new Promise((settle) => setTimeout(settle, 20));

    expect(screen.queryByText(/cannot search just now/)).toBeNull();
  });

  it('lets no request that never arrived cover what the term in the field found', async () => {
    let fail: (error: Error) => void = () => undefined;
    const api = {
      search: vi.fn(async (term: string) =>
        term === 'jo'
          ? new Promise<Response>((_resolve, reject) => {
              fail = reject;
            })
          : json([{ uid: 'jorn', name: 'Jessica Orn' }])
      )
    } satisfies SearchApi;
    render(PeopleSearch, { api, pause: 0 });

    await type('jo');
    await vi.waitFor(() => expect(api.search).toHaveBeenCalledWith('jo'));
    await type('r');
    await screen.findByRole('link', { name: /Jessica Orn/ });

    fail(new TypeError('Failed to fetch'));
    await new Promise((settle) => setTimeout(settle, 20));

    expect(screen.queryByText(/cannot search just now/)).toBeNull();
    expect(screen.getByRole('link', { name: /Jessica Orn/ })).toBeTruthy();
  });
});
