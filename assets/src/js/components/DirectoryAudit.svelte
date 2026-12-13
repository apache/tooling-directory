<script lang="ts">
  import { Alert, Button, Modal, ModalBody, ModalFooter, ModalHeader } from '@sveltestrap/sveltestrap';
  import PersonInline from '@/js/components/PersonInline.svelte';
  import { formatInLocalTimeZone } from '@/js/date';
  import { refusal } from '@/js/http';
  import {
    BY_DIRECTORY,
    describe,
    directoryApi,
    isPerson,
    putBack,
    shortEntry,
    type AuditRow,
    type Comparison,
    type DirectoryApi
  } from '@/js/libs/directory-audit';
  import { noNames, type Names, type NamesSource } from '@/js/libs/names';

  // What was changed round the roster, for the Secretary and an admin: first what somebody changed in the
  // groups the directory writes in LDAP - each an exception, and so on its own rather than marked in a list -
  // then how LDAP compared with the roster when it was last asked, then every change to LDAP, newest first.
  interface Props {
    api?: DirectoryApi;
    /** the names shown for uids: the Secretary's, and none for an admin */
    names?: NamesSource;
    /** where a person's profile is, the uid appended */
    profiles?: string;
  }

  let { api = directoryApi, names: asking = noNames, profiles }: Props = $props();

  let unexpected: AuditRow[] | undefined = $state(undefined);
  let every: AuditRow[] | undefined = $state(undefined);
  let comparison: Comparison | undefined = $state(undefined);
  let names: Names = $state({});
  let loadError: string | undefined = $state(undefined);
  let reads = 0;

  const load = async () => {
    const read = ++reads;
    try {
      const [unexpectedResponse, everyResponse, comparisonResponse] = await Promise.all([
        api.audit(true),
        api.audit(false),
        api.comparison()
      ]);
      if (read !== reads) {
        return;
      }
      for (const response of [unexpectedResponse, everyResponse, comparisonResponse]) {
        if (!response.ok) {
          const refused = await refusal(response);
          // reading the refusal takes a turn too, in which a newer read may have answered
          if (read === reads) {
            loadError = `Could not read the directory's audit log: ${refused}`;
          }
          return;
        }
      }
      const nextUnexpected = (await unexpectedResponse.json()) as AuditRow[];
      const nextEvery = (await everyResponse.json()) as AuditRow[];
      const nextComparison = (await comparisonResponse.json()) as Comparison;
      const nextNames = await asking();
      if (read === reads) {
        names = nextNames;
        unexpected = nextUnexpected;
        every = nextEvery;
        comparison = nextComparison;
        loadError = undefined;
      }
    } catch (e) {
      if (read === reads) {
        loadError = `Could not read the directory's audit log: ${e}`;
      }
    }
  };

  $effect(() => {
    void load();
  });

  // --- settling what was changed in LDAP round the roster ------------------------------------------

  let undoing: AuditRow | undefined = $state(undefined);
  let settling: number | undefined = $state(undefined);
  let settleError: string | undefined = $state(undefined);
  let settled: string | undefined = $state(undefined);

  /** One settlement: made, said, and the page read again - or refused, in the server's words. `again`
   * where asking again may answer differently: LDAP could not be written, or the server was not reached. */
  const settle = async (
    row: AuditRow,
    asking: () => Promise<Response>,
    saying: string
  ): Promise<'made' | 'refused' | 'again'> => {
    if (settling !== undefined) {
      return 'again';
    }
    settling = row.id;
    settleError = undefined;
    settled = undefined;
    let outcome: 'made' | 'refused' | 'again' = 'again';
    try {
      const response = await asking();
      if (response.ok) {
        outcome = 'made';
        settled = saying;
        // gone from what is left to settle whether or not the read below succeeds
        unexpected = unexpected?.filter((r) => r.id !== row.id);
      } else {
        outcome = response.status === 503 ? 'again' : 'refused';
        settleError = `Could not settle ${describe(row)}: ${await refusal(response)}`;
      }
    } catch (e) {
      settleError = `Could not settle ${describe(row)}: ${e}`;
    }
    await load();
    // after the read, so the row it settled is not offered again in between
    settling = undefined;
    return outcome;
  };

  const keep = (row: AuditRow) => void settle(row, () => api.keep(row.id), `Kept: ${describe(row)}.`);

  const undo = async () => {
    const row = undoing;
    // a refusal answers the same however often it is asked: it is said on the page, and the dialog closed
    if (row !== undefined && (await settle(row, () => api.undo(row.id), `Put back: ${putBack(row)}.`)) !== 'again') {
      undoing = undefined;
    }
  };
</script>

<!-- a comparison that could not run, so that the last one that did is not read as current -->
{#snippet failed(at: string, then: string)}
  <Alert color="warning" class="p-2" id="directory-comparison-failed">
    The comparison at <time datetime={at}>{formatInLocalTimeZone(at)}</time>
    could not run: {comparison?.failure}. {then}
  </Alert>
{/snippet}

{#snippet changes(rows: AuditRow[], id: string, settleable: boolean)}
  <div class="table-scroll">
    <table class="table" {id}>
      <thead>
        <tr>
          <th scope="col">When</th>
          <th scope="col">Entry</th>
          <th scope="col">Change</th>
          <th scope="col">By</th>
          {#if settleable}<th scope="col"><span class="visually-hidden">Settle</span></th>{/if}
        </tr>
      </thead>
      <tbody>
        {#each rows as row, index (`${row.at}-${index}`)}
          <tr>
            <td class="bat-roster-day"><time datetime={row.at}>{formatInLocalTimeZone(row.at)}</time></td>
            <td><code class="bat-directory-entry" title={row.entry}>{shortEntry(row.entry)}</code></td>
            <td>
              {describe(row)}
              {#if row.settledHow !== null}
                <div class="bat-roster-hint">
                  {row.settledHow} by
                  {#if row.settledBy !== null}<PersonInline
                      uid={row.settledBy}
                      name={names[row.settledBy]}
                      {profiles} />{:else}somebody{/if}
                </div>
              {/if}
            </td>
            <td>
              {#if row.by === BY_DIRECTORY}
                The directory
              {:else if isPerson(row.by)}
                <PersonInline uid={row.by} name={names[row.by]} {profiles} />
              {:else if row.by !== null}
                <code class="bat-directory-entry" title={row.by}>{shortEntry(row.by)}</code>
              {:else}
                <span class="text-muted">not named</span>
              {/if}
            </td>
            {#if settleable}
              <td class="text-end text-nowrap">
                <Button
                  color="danger"
                  outline
                  size="sm"
                  id="btn-undo-{row.id}"
                  aria-label="Undo in LDAP: {putBack(row)}"
                  onclick={() => ((undoing = row), (settleError = undefined))}>
                  Undo in LDAP
                </Button>
                <Button
                  color="secondary"
                  outline
                  size="sm"
                  id="btn-keep-{row.id}"
                  aria-label="Keep: {describe(row)}"
                  aria-busy={settling === row.id}
                  onclick={() => keep(row)}>
                  {settling === row.id ? 'Keeping' : 'Keep'}
                </Button>
              </td>
            {/if}
          </tr>
        {/each}
      </tbody>
    </table>
  </div>
{/snippet}

<div aria-busy={every === undefined && loadError === undefined}>
  {#if loadError !== undefined}
    <Alert color="danger" class="p-2 d-flex justify-content-between align-items-center gap-2">
      <p class="mb-0">{loadError}</p>
      <Button color="secondary" outline size="sm" onclick={() => void load()}>Retry</Button>
    </Alert>
  {/if}

  {#if unexpected !== undefined && every !== undefined && comparison !== undefined}
    <section class="card mb-3" id="unexpected" aria-labelledby="unexpected-title">
      <div class="card-header"><h2 id="unexpected-title">Changed in LDAP round the roster</h2></div>
      <div class="card-body">
        {#if settleError !== undefined && undoing === undefined}
          <Alert color="danger" class="p-2"><p class="mb-0">{settleError}</p></Alert>
        {/if}
        <p class="bat-roster-done" role="status">{settled ?? ''}</p>
        {#if unexpected.length === 0}
          <div class="bat-empty">
            <b>Nothing recorded to settle</b>
            A change somebody else makes to cn=pmc-chairs or cn=board - and, once the roster is of record, to a PMC's group
            - is listed here until you settle it. Each is a change the roster does not know about.
          </div>
        {:else}
          <p class="bat-roster-hint mt-0">
            Somebody other than the directory changed these groups, and the roster does not know of it. Undo in LDAP
            puts the group back as it was, where the roster agrees. Keep lets the change stand - while committee-info is
            put right by hand, say - and touches nothing.
          </p>
          {@render changes(unexpected, 'directory-unexpected-table', true)}
        {/if}
      </div>
    </section>

    <section class="card mb-3" id="comparison" aria-labelledby="comparison-title">
      <div class="card-header"><h2 id="comparison-title">Compared with the roster</h2></div>
      <div class="card-body">
        {#if !comparison.configured}
          <div class="bat-empty">
            <b>LDAP is not configured</b>
            This instance reads no LDAP, so nothing is compared with the roster and no change in LDAP is seen.
          </div>
        {:else if comparison.failedAt !== null && comparison.checkedAt === null}
          {@render failed(comparison.failedAt, 'None has run since the directory started.')}
        {:else if comparison.checkedAt === null}
          <div class="bat-empty">
            <b>Not compared since the directory started</b>
            LDAP is compared with the roster every night at 03:45 UTC.
          </div>
        {:else}
          {#if comparison.failedAt !== null}
            {@render failed(comparison.failedAt, 'Below is the last that did.')}
          {/if}
          <p class="bat-roster-hint mt-0">
            Last compared {formatInLocalTimeZone(comparison.checkedAt)}. It reports and changes nothing.
          </p>
          {#if comparison.differences.length === 0}
            <p class="mb-0">LDAP holds what the roster says of every group the directory writes.</p>
          {:else}
            <ul class="bat-directory-differences" id="directory-differences">
              {#each comparison.differences as difference, index (`${index}`)}
                <li><code>{difference}</code></li>
              {/each}
            </ul>
          {/if}
        {/if}
      </div>
    </section>

    <section class="card mb-3" id="every" aria-labelledby="every-title">
      <div class="card-header"><h2 id="every-title">Every change</h2></div>
      <div class="card-body">
        {#if every.length === 0}
          <div class="bat-empty">
            <b>No changes recorded</b>
            Each change the directory makes to LDAP, and each one it sees somebody else make, is listed here as it happens.
          </div>
        {:else}
          {@render changes(every, 'directory-every-table', false)}
        {/if}
      </div>
    </section>
  {/if}
</div>

<Modal isOpen={undoing !== undefined} toggle={() => (undoing = settling !== undefined ? undoing : undefined)}>
  <ModalHeader>Undo in LDAP</ModalHeader>
  <ModalBody>
    {#if settleError !== undefined}
      <Alert color="danger" class="p-2"><p class="mb-0">{settleError}</p></Alert>
    {/if}
    {#if undoing !== undefined}
      <p class="mb-0">
        The directory will {putBack(undoing)} and log the write as its own. Where the roster holds the group as the change
        left it, it refuses, since its next write would undo this.
      </p>
    {/if}
  </ModalBody>
  <ModalFooter>
    {#if undoing !== undefined}
      <Button color="danger" id="btn-confirm-undo" aria-busy={settling === undoing.id} onclick={undo}>
        {settling === undoing.id ? 'Putting back' : 'Put it back'}
      </Button>
    {/if}
    <Button color="secondary" onclick={() => (undoing = settling !== undefined ? undoing : undefined)}>Cancel</Button>
  </ModalFooter>
</Modal>
