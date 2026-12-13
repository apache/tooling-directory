<script lang="ts">
  // A person who is an attribute of the row, not its subject: one line, the name only, linked to their profile
  // (design book chapter 07, "Person inline"). The profile is BAT's until the person page comes here, so the link
  // leaves this tool and says so (chapter 09). A uid with no name known is shown as itself.
  interface Props {
    uid: string;
    name?: string;
    /** where profiles are, the uid appended; none, and the person is not linked */
    profiles?: string;
  }

  let { uid, name, profiles }: Props = $props();
</script>

{#if profiles}
  <a href="{profiles}{encodeURIComponent(uid)}" rel="noopener">
    {name ?? uid}
    <span class="visually-hidden">(BAT)</span>
    <i class="bi bi-box-arrow-up-right bat-away" aria-hidden="true"></i>
  </a>
{:else}
  {name ?? uid}
{/if}
