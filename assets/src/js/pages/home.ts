import { mount } from 'svelte';
import DirectoryAudit from '@/js/components/DirectoryAudit.svelte';
import DirectoryConsistency from '@/js/components/DirectoryConsistency.svelte';
import RoleSummary from '@/js/components/RoleSummary.svelte';
import { everyName, noNames } from '@/js/libs/names';

// The server renders the reader and their roles into the placeholder (home.html); the
// island turns them into a sentence. No placeholder means nobody is signed in.
const target = document.getElementById('role-summary');
if (target !== null) {
  const roles: unknown = JSON.parse(target.dataset.roles ?? '[]');
  mount(RoleSummary, {
    target,
    props: {
      uid: target.dataset.uid ?? '',
      roles: Array.isArray(roles) ? roles.filter((role): role is string => typeof role === 'string') : []
    }
  });
}

// The directory, for a reader who may read it: one source of names for both cards, so every account is read once,
// and none at all for a reader who may not read names (home.html says which).
const audit = document.getElementById('directory-audit');
const consistency = document.getElementById('directory-consistency');
if (audit !== null && consistency !== null) {
  const names = audit.dataset.names === 'yes' ? everyName() : noNames;
  const profiles = audit.dataset.profiles || undefined;
  mount(DirectoryAudit, { target: audit, props: { names, profiles } });
  mount(DirectoryConsistency, { target: consistency, props: { names, profiles } });
}
