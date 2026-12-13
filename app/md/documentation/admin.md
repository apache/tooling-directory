Admins (the Tooling team) look after the instance.

## The directory

*Home* shows admins the directory's audit log and its two checks, as it shows the
Secretary, since the audit log is how a change made round the directory is found and
settled. An admin may *Undo in LDAP* or *Keep* a change made round the roster, as the
Secretary can. People are shown by uid; a change to an account still says the name or
the address before and after.

## Server status

*Server status*, in the sidebar, says which database the instance runs on, which
migration it is at, whether outgoing mail is configured, how far the directory has got
through the roster's changes, what it last read of LDAP and of the roles, how its pubsub
listeners are doing, and when the nightly check last ran. From there, *Browse the
database* lists the tables an admin may browse, and only the columns listed for each.
