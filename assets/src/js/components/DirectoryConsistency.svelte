<script lang="ts">
  import { Alert, Button } from '@sveltestrap/sveltestrap';
  import PersonInline from '@/js/components/PersonInline.svelte';
  import { formatInLocalTimeZone } from '@/js/date';
  import { refusal } from '@/js/http';
  import {
    consistencyApi,
    findings,
    locks,
    wasThe,
    type Closed,
    type Consistency,
    type ConsistencyApi
  } from '@/js/libs/directory-consistency';
  import { noNames, type Names, type NamesSource } from '@/js/libs/names';

  // What the directory's daily run found in LDAP that does not hold together, for the Secretary and an
  // admin: project groups with no body, the committers group against the groups and the accounts, and
  // banned or closed accounts. It reports; nothing here changes LDAP.
  interface Props {
    api?: ConsistencyApi;
    /** the names shown for uids: the Secretary's, and none for an admin */
    names?: NamesSource;
    /** where a person's profile is, the uid appended */
    profiles?: string;
  }

  let { api = consistencyApi, names: asking = noNames, profiles }: Props = $props();

  let consistency: Consistency | undefined = $state(undefined);
  let names: Names = $state({});
  let loadError: string | undefined = $state(undefined);
  let reads = 0;

  const load = async () => {
    const read = ++reads;
    try {
      const response = await api.consistency();
      if (read !== reads) {
        return;
      }
      if (!response.ok) {
        const refused = await refusal(response);
        if (read === reads) {
          loadError = `Could not read what LDAP was checked for: ${refused}`;
        }
        return;
      }
      const next = (await response.json()) as Consistency;
      // a report is what names people: with none, there is nobody to ask a name for
      const nextNames = next.report !== null ? await asking() : names;
      if (read === reads) {
        names = nextNames;
        consistency = next;
        loadError = undefined;
      }
    } catch (e) {
      if (read === reads) {
        loadError = `Could not read what LDAP was checked for: ${e}`;
      }
    }
  };

  $effect(() => {
    void load();
  });

  /** Why a closed account is listed: its locks, the groups it is still in, or both. */
  const why = (row: Closed): string[] => {
    const reasons = [];
    const disagree = locks(row);
    if (disagree !== null) {
      reasons.push(disagree);
    }
    if (row.groups.length > 0) {
      reasons.push(`still in ${row.groups.join(', ')}`);
    }
    return reasons;
  };
</script>

{#snippet person(uid: string)}
  <PersonInline {uid} name={names[uid]} {profiles} />
{/snippet}

{#snippet everyone(uids: string[])}
  {#each uids as uid, index (uid)}{index > 0 ? ', ' : ''}{@render person(uid)}{/each}
{/snippet}

{#snippet failed(at: string, then: string)}
  <Alert color="warning" class="p-2" id="directory-consistency-failed">
    The check at <time datetime={at}>{formatInLocalTimeZone(at)}</time>
    could not run: {consistency?.failure}. {then}
  </Alert>
{/snippet}

<section
  class="card mb-3"
  id="consistency"
  aria-labelledby="consistency-title"
  aria-busy={consistency === undefined && loadError === undefined}>
  <div class="card-header"><h2 id="consistency-title">Checked within LDAP</h2></div>
  <div class="card-body">
    {#if loadError !== undefined}
      <Alert color="danger" class="p-2 d-flex justify-content-between align-items-center gap-2">
        <p class="mb-0">{loadError}</p>
        <Button color="secondary" outline size="sm" onclick={() => void load()}>Retry</Button>
      </Alert>
    {/if}

    {#if consistency !== undefined}
      {#if !consistency.configured}
        <div class="bat-empty">
          <b>LDAP is not configured</b>
          This instance reads no LDAP, so nothing in it is checked.
        </div>
      {:else if consistency.report === null && consistency.failedAt !== null}
        {@render failed(consistency.failedAt, 'None has run since the directory started.')}
      {:else if consistency.report === null}
        <div class="bat-empty">
          <b>Not checked since the directory started</b>
          LDAP is checked with the comparison every night at 03:45 UTC.
        </div>
      {:else}
        {@const report = consistency.report}
        {#if consistency.failedAt !== null}
          {@render failed(consistency.failedAt, 'Below is the last that did.')}
        {/if}
        <p class="bat-roster-hint mt-0">
          Last checked {formatInLocalTimeZone(report.checkedAt)}, finding {findings(report)}
          {findings(report) === 1 ? 'thing' : 'things'}. It reports and changes nothing.
        </p>

        <h3 class="h6 mt-3" id="no-body-title">Groups with no body</h3>
        {#if report.noBody.length === 0}
          <p>Every project group is a current body's or an incubating podling's.</p>
        {:else}
          <div class="table-scroll">
            <table class="table" id="directory-no-body" aria-labelledby="no-body-title">
              <thead>
                <tr>
                  <th scope="col">Group</th>
                  <th scope="col">The group of</th>
                </tr>
              </thead>
              <tbody>
                {#each report.noBody as row (row.group)}
                  <tr>
                    <td><code class="bat-directory-entry">cn={row.group}</code></td>
                    <td>{wasThe(row)}</td>
                  </tr>
                {/each}
              </tbody>
            </table>
          </div>
        {/if}

        <h3 class="h6 mt-3" id="committers-title">The committers group</h3>
        {#if report.outside.length + report.notCommitters.length + report.noAccount.length + report.roleOnly.length + report.unixOnly.length === 0}
          <p>
            Every account that can log in is a committer, every committer has an account, and every project group's
            people are committers{report.roleGroup ? '. The unix and the role group hold the same people.' : '.'}
          </p>
        {:else}
          <div class="table-scroll">
            <table class="table" id="directory-committers" aria-labelledby="committers-title">
              <thead>
                <tr>
                  <th scope="col">Finding</th>
                  <th scope="col">Accounts</th>
                </tr>
              </thead>
              <tbody>
                {#each report.outside as row (row.group)}
                  <tr>
                    <td>
                      In <code class="bat-directory-entry">cn={row.group}</code>
                      and not a committer
                    </td>
                    <td>{@render everyone(row.uids)}</td>
                  </tr>
                {/each}
                {#if report.notCommitters.length > 0}
                  <tr>
                    <td>Can log in and is not a committer</td>
                    <td>{@render everyone(report.notCommitters)}</td>
                  </tr>
                {/if}
                {#if report.noAccount.length > 0}
                  <tr>
                    <td>A committer with no account</td>
                    <td>{report.noAccount.join(', ')}</td>
                  </tr>
                {/if}
                {#if report.roleOnly.length > 0}
                  <tr>
                    <td>In the role group and not the unix group</td>
                    <td>{@render everyone(report.roleOnly)}</td>
                  </tr>
                {/if}
                {#if report.unixOnly.length > 0}
                  <tr>
                    <td>In the unix group and not the role group</td>
                    <td>{@render everyone(report.unixOnly)}</td>
                  </tr>
                {/if}
              </tbody>
            </table>
          </div>
        {/if}
        {#if !report.roleGroup}
          <p class="bat-roster-hint">
            LDAP has no role group of committers, so the unix group is held against nothing.
          </p>
        {/if}

        <h3 class="h6 mt-3" id="closed-title">Banned and closed accounts</h3>
        <p class="bat-roster-hint mt-0">
          {report.closedCount}
          {report.closedCount === 1 ? 'account is' : 'accounts are'} banned or let in by no login shell. Listed are those
          whose two locks disagree, or that are still in a group.
        </p>
        {#if report.closed.length === 0}
          <p class="mb-0">Each is banned and shut out alike, and in no group.</p>
        {:else}
          <div class="table-scroll">
            <table class="table mb-0" id="directory-closed" aria-labelledby="closed-title">
              <thead>
                <tr>
                  <th scope="col">Account</th>
                  <th scope="col">asf-banned</th>
                  <th scope="col">Login shell</th>
                  <th scope="col">Why it is listed</th>
                </tr>
              </thead>
              <tbody>
                {#each report.closed as row (row.uid)}
                  <tr>
                    <td>{@render person(row.uid)}</td>
                    <td>{row.bannedAs ?? 'not set'}</td>
                    <td>
                      {#if row.shell !== null}<code>{row.shell}</code>{:else}none{/if}
                    </td>
                    <td>{why(row).join('; ')}</td>
                  </tr>
                {/each}
              </tbody>
            </table>
          </div>
        {/if}
      {/if}
    {/if}
  </div>
</section>
