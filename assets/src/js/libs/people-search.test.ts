import { afterEach, describe, expect, it, vi } from 'vitest';
import { personPage, searchApi } from '@/js/libs/people-search';

describe('searchApi', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('asks the search for the term, as one parameter, for json', async () => {
    const fetching = vi.fn(async () => new Response('[]'));
    vi.stubGlobal('fetch', fetching);

    await searchApi.search('Zoë & co');

    expect(fetching).toHaveBeenCalledWith('/api/directory/search?q=Zo%C3%AB+%26+co', {
      method: 'GET',
      headers: { Accept: 'application/json' }
    });
  });
});

describe('personPage', () => {
  it('is the page of the uid, which stays one segment of the path', () => {
    expect(personPage('jorn')).toBe('/people/jorn');
    expect(personPage('a/b?c')).toBe('/people/a%2Fb%3Fc');
  });
});
