// The names the directory's pages show for uids. The page shows them to the Secretary alone: an admin reads the
// audit log and the checks (AGENTS.md), and is shown uids - though a row of the audit log for a change to an account
// still says the name or the address before and after. `/api/directory/people` answers every account at once, so a
// page asks it once and every card on it reads the same answer.

import { jsonRequest, optional } from '@/js/http';

/** A name for each uid the directory knows. A uid with none is shown as itself, which still says who. */
export type Names = Record<string, string>;

interface Person {
  uid: string;
  name: string;
}

/** What a card asks for the names it shows. */
export type NamesSource = () => Promise<Names>;

/** No names: a reader who may not read them, and a card driven without a server. */
export const noNames: NamesSource = async () => ({});

/**
 * Every account's name, asked once and the answer kept for as long as the page is open. An answer that could not
 * be had is not kept, so the next read asks again; until then the cards show uids.
 */
export function everyName(
  asking: () => Promise<Response> = () => fetch('/api/directory/people', jsonRequest('GET'))
): NamesSource {
  let answer: Promise<Names> | undefined;
  return () => {
    answer ??= optional<Person[]>(asking).then((people) => {
      if (people === undefined) {
        answer = undefined;
        return {};
      }
      return Object.fromEntries(people.map((person) => [person.uid, person.name]));
    });
    return answer;
  };
}
