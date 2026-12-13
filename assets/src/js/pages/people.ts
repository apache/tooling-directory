import { mount } from 'svelte';
import PeopleSearch from '@/js/components/PeopleSearch.svelte';

mount(PeopleSearch, { target: document.getElementById('people-search')! });
