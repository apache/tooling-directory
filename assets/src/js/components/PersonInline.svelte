<script lang="ts">
  import { personPage } from '@/js/libs/people-search';

  // A person who is an attribute of the row, not its subject: one line, the name only, linked to their page here
  // (design book chapter 07, "Person inline"). A uid with no name known is shown as itself.
  interface Props {
    uid: string;
    name?: string;
  }

  let { uid, name }: Props = $props();
</script>

<a href={personPage(uid)}>{name ?? uid}</a>
