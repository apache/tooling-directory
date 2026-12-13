Directory will keep the ASF's LDAP groups, the names and member status that it writes
into LDAP, the LDAP audit log and the people API that the other services read.
It is one of the services that replace Whimsy; the plan is in
`apache/tooling-migration`.

This page grows with the tool. Each section below describes one role's work;
the ones marked *yours* are the roles you hold.

## Who can see what

The directory holds personal data. The Secretary sees it, and the admins of this tool
see its audit log and its checks, with people shown by uid. Anyone signed in can search
for a person by Apache ID or name under *People*, and read their page: their name, their
apache.org address and any other LDAP holds, their groups and their membership. Who else may read or change
the directory is still to be decided.
