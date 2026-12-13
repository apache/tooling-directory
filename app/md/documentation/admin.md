Admins (the members of `cn=tooling` and `cn=infrastructure-root`) look after the
instance.

## The directory

*Home* shows admins the directory's audit log and its two checks, as it shows the
Secretary, since the audit log is how a change made round the directory is found and
settled. An admin may *Undo in LDAP* or *Keep* a change made round the roster, as the
Secretary can. People are shown by uid, each linked to their page under *People*; a
change to an account still says the name or the address before and after.

## Data browser

*Data browser*, in the sidebar under *Administration*, lists the tables an admin may
browse, and only the columns listed for each.

## Server status

*Server status*, below it in the sidebar, says when the instance started, its Python
version, whether it is in dev mode, which database and migration it runs on, whether
outgoing mail and LDAP are configured, which roster it follows, how far the directory
has got through the roster's changes, how many accounts, admins and Secretaries it last
read and when, how its pubsub listeners are doing, and when the daily check last ran. It
counts people, and never names them.
