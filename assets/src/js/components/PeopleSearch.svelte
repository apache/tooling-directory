<script lang="ts">
  import { Alert, Button, Input, Label } from '@sveltestrap/sveltestrap';
  import { refusal } from '@/js/http';
  import {
    FEWEST_LETTERS,
    personPage,
    SEARCHED_AT_ONCE,
    searchApi,
    type Found,
    type SearchApi
  } from '@/js/libs/people-search';

  // The committer search: a field, and the people it finds as person blocks (design book chapter 07), each linking
  // to their page. It asks once the reader pauses, and draws only the newest search's answer: a slower answer to an
  // earlier term would otherwise replace the list for the term in the field.
  interface Props {
    api?: SearchApi;
    /** how long the reader pauses before the field is searched, in ms */
    pause?: number;
  }

  let { api = searchApi, pause = 250 }: Props = $props();

  let term = $state('');
  let found: Found[] | undefined = $state(undefined);
  /** the term whose answer `found` is: the field may hold another by now */
  let shown = $state('');
  let failed: string | undefined = $state(undefined);
  let searches = 0;
  let waiting: ReturnType<typeof setTimeout> | undefined;

  const asked = $derived(term.trim());

  const search = async () => {
    const searched = ++searches;
    const wanted = asked;
    if (wanted.length < FEWEST_LETTERS) {
      found = undefined;
      failed = undefined;
      return;
    }
    try {
      const response = await api.search(wanted);
      if (!response.ok) {
        const refused = await refusal(response);
        if (searched === searches) {
          failed = `The directory cannot search just now: ${refused}`;
        }
        return;
      }
      const next = (await response.json()) as Found[];
      if (searched === searches) {
        found = next;
        shown = wanted;
        failed = undefined;
      }
    } catch (e) {
      if (searched === searches) {
        failed = `The directory cannot search just now: ${e}`;
      }
    }
  };

  let field: HTMLInputElement | undefined = $state(undefined);

  const clear = () => {
    term = '';
    typed();
    field?.focus();
  };

  const typed = () => {
    clearTimeout(waiting);
    // a newer term makes any answer still on its way an old one, before this one is even asked
    searches++;
    waiting = setTimeout(() => void search(), pause);
  };
</script>

<div class="bat-people-search">
  <Label for="people-search-term">Apache ID or name</Label>
  <Input
    id="people-search-term"
    type="search"
    autocomplete="off"
    spellcheck={false}
    aria-describedby="people-search-hint"
    bind:value={term}
    bind:inner={field}
    oninput={typed} />
  <p class="bat-roster-hint" id="people-search-hint">
    At least {FEWEST_LETTERS} letters. Case and accents do not matter.
  </p>

  {#if failed !== undefined}
    <Alert color="danger" class="p-2 d-flex justify-content-between align-items-center gap-2">
      <p class="mb-0">{failed}</p>
      <Button color="secondary" outline size="sm" onclick={() => void search()}>Retry</Button>
    </Alert>
  {/if}

  <p class="visually-hidden" role="status">
    {#if found !== undefined && failed === undefined}
      {found.length === 1 ? `1 account found for ${shown}` : `${found.length} accounts found for ${shown}`}
    {/if}
  </p>

  {#if found !== undefined && failed === undefined}
    {#if found.length === 0}
      <div class="bat-empty">
        <b>No account matches “{shown}”</b>
        The search looks at Apache IDs and the public names LDAP holds.
        <div class="mt-2">
          <Button color="secondary" outline size="sm" onclick={clear}>Clear the search</Button>
        </div>
      </div>
    {:else}
      <ul class="list-unstyled bat-people-found" aria-label="Accounts found">
        {#each found as person (person.uid)}
          <li>
            <a class="bat-person" href={personPage(person.uid)}>
              <span class="bat-person-name">{person.name ?? person.uid}</span>
              <span class="bat-person-sub"><span class="bat-person-uid">{person.uid}</span></span>
            </a>
          </li>
        {/each}
      </ul>
      {#if found.length >= SEARCHED_AT_ONCE}
        <p class="bat-roster-hint">The first {SEARCHED_AT_ONCE} accounts found: add letters to narrow the search.</p>
      {/if}
    {/if}
  {/if}
</div>

<style>
  .bat-people-search {
    max-width: 40rem;
  }

  .bat-people-found li {
    padding: var(--bat-space-2) 0;
    border-bottom: 1px solid var(--bat-rule-soft);
  }
</style>
