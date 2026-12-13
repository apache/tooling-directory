// The committer search, as its page asks it: `GET /api/directory/search?q=`, which answers uids and public names to
// anyone signed in (app/directory/api/people.py).

import { jsonRequest } from '@/js/http';

export interface Found {
  uid: string;
  /** the public name LDAP has, or null where it has none */
  name: string | null;
}

/** The most accounts one search answers (`people.SEARCHED_AT_ONCE`): a full page says to narrow the search. */
export const SEARCHED_AT_ONCE = 50;

/** The fewest letters a search asks with: the server answers nothing for fewer. */
export const FEWEST_LETTERS = 2;

/** The requests the page makes, so it can be driven without a server. */
export interface SearchApi {
  search(term: string): Promise<Response>;
}

export const searchApi: SearchApi = {
  search: (term) => fetch(`/api/directory/search?${new URLSearchParams({ q: term })}`, jsonRequest('GET'))
};

/** Where a person's page is. */
export function personPage(uid: string): string {
  return `/people/${encodeURIComponent(uid)}`;
}
