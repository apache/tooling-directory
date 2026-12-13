The Secretary's role is held by the Secretary and the Assistant Secretary, as the
roster records them. They can do everything the tool offers except the administration
pages, which are for admins.

## The directory

*Home* shows the directory: what has changed in LDAP, and what in it does not hold
together. People are shown by name, linked to their page under *People*; somebody
with no name in LDAP is shown by uid.

- **Changed in LDAP round the roster** lists each change somebody other than the
  directory made to `cn=pmc-chairs` or `cn=board` - and, once the roster is of record,
  to a PMC's group. The roster does not know of these. *Undo in LDAP* puts the group
  back as it was, after asking; the directory refuses where the roster holds the group
  as the change left it, since its next write would undo the undo. *Keep* lets the
  change stand, while committee-info is put right by hand, say, and touches nothing.
  Each change stays listed until somebody settles it, the latest 200 at most.
- **Compared with the roster** is what LDAP held against the roster when they were last
  compared, every night at 03:45 UTC. It reports and changes nothing.
- **Every change** is the audit log: each change the directory made to LDAP, and each
  one it saw somebody else make, the latest 200 and newest first, with who settled it.
- **Checked within LDAP** is what the same nightly run found that does not hold
  together: project groups with no body, the committers group against the groups and
  the accounts, and banned or closed accounts.
