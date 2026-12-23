# The directory

What the roster says about the Foundation's people, carried into LDAP by a service that reads the roster's changes
and nothing else. It ran inside the Board Agenda Tool (BAT, [apache/tooling-agenda](https://github.com/apache/tooling-agenda))
until it moved here; this page is BAT's `docs/directory-service.md` as it was at the move (50ad9247), with what was
BAT's own left out. Where it says BAT, it means BAT core: the service that asks the directory who a uid is, seats
its directors and admins from the groups, and checks the directory's status, over HTTP.

It reads the roster rather than the board records feed because the roster is where every change to who is in what
arrives - the board's decisions through that feed, a chair adding a committer, a director resigning, an edit to
committee-info.txt made by hand - and LDAP follows all of them, not only the board's.

## What the secretary sees

The post-meeting apply does not write LDAP. It publishes the meeting's record, and
the checklist says so in the line **Publish the meeting's record**. A resolution
parked for manual follow-up is not published, and its row still names the LDAP
groups among what the secretary does by hand.

What became of the record is not on the checklist. It is on the server status page
(`/admin/server-status`): what the roster service made of each publication, and below
it what the directory service made of each of the roster's changes - carried out,
failed with its reason, waiting on the failure ahead of it, not carried out yet, or no
LDAP configured. The change the directory stopped at is listed however old it is.

## The path

```text
the roster changes                 the feed, the write API, an import, a read-back
  -> store.save                    compares each body before and after
  -> rosterchange logged           the roster's app/roster/change_feed.py
  -> notification                  pubsub topic "roster", or in-process
directory service
  -> catch up from its place       app/directory/__init__.py   rostercursor
     reading GET /api/roster/changes, through app/roster/client.py
  -> LDAP                          app/directory/write.py      one change at a time
```

**A notification only wakes the service.** What it carries out comes from the log, so a
lost notification costs a delay and nothing else. The service also catches up every
hour (`app/tasks.py`).

**The changes are carried out in the order the roster made them, and a failure holds
everything after it back.** It is recorded with its reason, the catch-up stops there,
and it is tried again at the next one. A member added and then removed must reach LDAP
in that order. So a failure that persists stops the directory, and /admin shows which
change and why.

**The first reading of the files logs nothing.** It is where the roster starts, not
something that changed in it; announced, it would have the directory square LDAP with
the whole Foundation at once.

## What a change is carried out as

| In the roster | In LDAP |
| ------------- | ------- |
| a PMC established | its project group created, with the PMC as owners and members - or, where it exists, its owners squared with the PMC |
| a PMC member joined | an owner and a member of the group |
| a PMC member left | no longer an owner; still a member, as a committer |
| a committer joined, left | a member of the group, or not |
| a PMC established or ended, or its chair changed | `cn=pmc-chairs` squared with the chairs of the current PMCs |
| a director joined or left the board | `cn=board` - and so does a seat the board filled or a director left while the record has no board, before committee-info.txt has its directors table |
| a merge's joining members | owners and members of the group taking the works on: the resolution puts them on its PMC |
| a rename | nothing: the group is renamed with the rest of the infrastructure rename |
| a committee or an office | nothing: they have no group |

A PMC's group is `cn=` the slug of its name, as the board records feed names a
project, and not the record's own id - committee-info.yaml's key, which need not be the
same - or, after a rename, of a name it had: LDAP's group is renamed by hand with the
rest of the infrastructure rename, and until then a change still finds it under the old one. A
change logged before the rename and carried out after it - the directory held up behind a failure
while Infra renamed the group - finds it under the PMC's name now. The writes and the daily
comparison look in one order (`dns.project_cns`): the slug of the name now, then the slug and the id
of each name it had, the latest first, then its id. So where Infra copied the group rather than
renaming it, the write goes to the group the comparison reads. A PMC established after a rename is
squared in its group under any of those names, and a new group is named for the name now. A
PMC established with nobody on it is refused rather than written as an empty group, which LDAP's
schema refuses anyway. A vacant chair is `notinavail` in the record and nobody in `cn=pmc-chairs`. Every
write is idempotent - a member added only where missing, removed only where present -
so a change carried out again, after a failure part way, does no harm.

## Who a uid is

The directory is who BAT asks who a uid is (`app/directory/people.py`). It reads every account in
LDAP once - its public name and its addresses - and keeps them in memory. After that it reads one
account again when LDAP's change event names it, and all of them again once a day and after a gap in
the events. BAT's roster takes its accounts from here, and the directors and admins from the groups
the directory reads (`cn=board`, `cn=infrastructure-root`, `cn=tooling`), rather than reading LDAP
itself.

| Method | Path | What it answers | Who may |
| --- | --- | --- | --- |
| `GET` | `/api/directory/people` | every account, `[{uid, name, mail}]`, by uid | the Secretary and an admin, BAT core, the roster |
| `GET` | `/api/directory/search?q=` | the accounts whose uid or public name holds the term, case and accents aside: `[{uid, name}]`, at most 50, the uid itself first; none for fewer than two letters | anyone signed in |
| `GET` | `/api/directory/people/<uid>` | one account; 404 where there is none | anyone signed in |
| `GET` | `/api/directory/people/<uid>/groups` | the account's project groups and, of the service groups, only `cn=board` and `cn=pmc-chairs`: `{uid, projects: [{cn, owner}], services: [cn]}`, each in cn order; 404 where there is no account | anyone signed in |
| `GET` | `/api/directory/accounts-created?since=&until=` | the accounts LDAP created in the period, both days included, either bound left out for none: `{days: {uid: day}, undated, as_of}`, or null where the directory cannot say; 400 for a period that is not one | the Secretary and an admin, BAT core |
| `GET` | `/api/directory/projects/<cn>/members` | the uids in a project group, `[uid]`; 404 where there is none, 503 without LDAP | the Secretary and an admin, BAT core |
| `GET` | `/api/directory/groups/<cn>/members` | the uids in `cn=board`, `cn=infrastructure-root` or `cn=tooling`, `[uid]`; 400 for any other group, 503 without LDAP or the group | BAT core; the roster on its own and Secretary records, for the admins' two |
| `POST` | `/api/directory/refresh` | reads every account and group again now, and answers `null` once the reading is over; a reading that fails is logged and leaves the last | BAT core alone |

The three routes of `/api/directory/people`, and the search, answer 503 until the directory has read LDAP. Without LDAP configured - tests, an instance in
development - the directory knows nobody, and says so with an empty answer, and a 404 for one account.
The groups are not kept in memory as the accounts are: each request searches `ou=project` for the
groups with the account as `member` or `owner`, and `ou=groups,ou=services` for `cn=board` and
`cn=pmc-chairs` with it as `member` (`people.groups_of`, `people.ROSTER_SERVICES`), and answers 503
where LDAP cannot be read just then. The search runs with BAT's own credentials, so it answers only the
service groups the directory squares with the roster: the others - `cn=infrastructure-root`,
`cn=tooling` and the rest - are not served to a reader by anything in BAT, and this does not start to.
`GET /api/directory/groups/<cn>/members` answers the members of `cn=board`, `cn=infrastructure-root` and
`cn=tooling` to BAT core, which seats its directors and admins from them, and `cn=infrastructure-root` and
`cn=tooling` to the roster where it runs on its own, which reads its admins from them (apache/tooling-agenda#1282),
and to Secretary records, which reads its admins from them (apache/tooling-secretary-records#46), each by the JWT it
signs; the roster or Secretary records asking for `cn=board` is 403, a session is refused (`callable_only_by`), and
any other group is 400 (`people.ASKED_SERVICES`).
The roster's page of a person (`/roster/people/<uid>`) reads the name and the groups from here.

The directory's own pages of people are open to anyone signed in, as Whimsy's committer search and person page
are to any committer (`app/client/people.py`). `/people` searches by uid or public name, through
`/api/directory/search`, which answers no address. `/people/<uid>` shows the account as the directory reads it - the
name, the apache.org address every account has and any other LDAP holds, the project groups and the two service
groups - and the person's standing, which BAT core reads
from members.txt and answers the directory alone (`GET /api/people/<uid>/standing`, `app.agenda.client`) until
Secretary records answers it. The person's legal name and members.txt's addresses are not on it: for the person and
the Secretaries, it links to their BAT profile, at `agenda.public_url`.

The same reading of every account asks for `createTimestamp`, the day LDAP created it, which a server
answers only to a search that names it. The day is kept beside the accounts, not in what the routes above
answer: `client.accounts_created(since, until)` says who got an account in a period, for the reporting
digest, and `GET /api/directory/accounts-created` answers it - not under `/people/`, where it would be the route
of an account of that name. It answers
the last reading that succeeded, with when it began and how many accounts have no creation date it can give; a
period is covered only where its last day had ended, in UTC, before that reading began. Where LDAP is not
configured, or dates no account at all, it answers None, not an empty answer that would say nobody arrived.

LDAP dates most accounts made before May 2009 on 2009-05-19, the day they were moved, which is not when they were
made. The directory answers a correction before LDAP's date where it has one: the table `accountcreated`, which
migration 0003 filled once with the 1995 corrections Whimsy made in `override-dates.rb`
(`app/db/migrations/data/0003_override_dates.txt`, source `whimsy:override-dates`). The app reads them as it starts,
before it first reads LDAP. An account LDAP dates 2009-05-19 that has no correction is counted as undated
(apache/tooling-migration#40). The admin data browser shows the table.

## The audit log

LDAP is the records' projection, so a change made in it round the records is one they do not know.
The directory logs every change to LDAP it makes or sees, in `directoryaudit`
(`app/directory/audit.py`):

- **Its own writes,** as it makes them: the group, who was added or removed as a member or an owner,
  and the roster change carried out.
- **Anybody else's,** on LDAP's change event. The directory listens to the `ldap` topic
  (`app/tasks.py`), and hands each event to `directory.on_ldap_event`. The
  directory takes the entry that changed from the event's `dn`, reads it again, logs how it differs from the last
  reading, and names whoever LDAP says modified it last (`modifiersName`). A change by somebody else
  to a group the directory writes - a current PMC's project group, under its name or a name it had,
  `cn=pmc-chairs`, `cn=board` - is *unexpected*, and the server status page lists it. Until the roster
  is of record a PMC's roster is committee-info.txt's, and Whimsy writes its group as it is edited,
  so only `cn=pmc-chairs` and `cn=board` are unexpected then. A change to an account's name or addresses is
  logged, and is not unexpected: names are not the directory's to write yet.
- **What nobody announced.** At startup, after a gap in the events, and once a day, the directory
  reads every account and every group it writes again, and logs what changed since its last reading.
  The first reading after a restart compares with the last run's, which the directory keeps in its
  database (`seengroup`, `seenperson`, never shown); only the first reading ever logs nothing.
- **What its own write would hide.** A difference between what the directory last read of a group and
  what it finds there as it writes is somebody else's change, and is logged before the write is.

A change made while the directory was stopped is logged at its first reading after, with whoever LDAP
names as the last to modify the group - the last change of several, if several people made one. The
daily comparison is what finds a change nobody saw.

## The daily comparison

Once a day (`app/tasks.py`) the directory compares the groups it writes with the roster
(`app/directory/drift.py`), and the server status page shows what differs:

- a current PMC's project group: its owners are the PMC, and its members include the PMC and the
  committers, where the roster tracks them;
- `cn=pmc-chairs`: the chairs of the current PMCs, nobody for a vacant chair;
- `cn=board`: the directors, where the roster has a board.

A member the roster does not know is not reported: one who left the PMC stays a member as a committer,
and the roster's committers are younger than the groups. Nothing is written back. A difference has a
cause, and until somebody knows it, writing over it could take back a change that was right.

## What does not hold together in LDAP

In the same run, after the comparison, the directory reads LDAP for what does not hold together in it
(`app/directory/consistency.py`). These are the parts of Whimsy's consistency pages that need only LDAP
and the roster's record: `roster/other`, `secretary/ldap-check` and `ldap-check-banned`, which Infra
reads as `infra/ldap-check-banned`. `GET /api/directory/consistency` serves the last answer, and the
`/directory` page shows it under **Checked within LDAP**. The Secretary and an admin may read it; BAT's
admins are `cn=infrastructure-root` and `cn=tooling`, so Infra's realm reads it too.

- **Groups with no body.** A project group under `ou=project` that is no current body's - under its
  name or a name it had - and no incubating podling's. Each is said to be the group of an ended body
  (or one merged into another), of a podling that graduated, retired or renamed, or of nothing known.
  The record and the podlings come through the roster's client (`app.roster.client`: `record` and
  `podlings`), as the comparison reads them.
- **The committers group.** `cn=committers,ou=groups` is the unix group, `memberUid` per uid, and
  `cn=committers,ou=role,ou=groups` the role group, `member` per dn, where Whimsy's
  `lib/whimsy/asf/ldap.rb` has them. Reported: a project group's owners and members who are not in the
  unix group; accounts under `ou=people` that can log in and are not in it; members of it with no
  account; and the two groups against each other, where the role group exists.
- **Banned and closed accounts.** An account is banned where `asf-banned` is `yes`, and closed where
  its login shell lets nobody in or it has none, as Whimsy's `ASF::Person#nologin?` reads it.
  Reported: an account where the two disagree, an account that can log in with `asf-banned` set to
  anything but `yes`, and a banned or closed account still in a project group, `cn=pmc-chairs`,
  `cn=board` or either committers group. These attributes are read with a search of the directory's
  own; `app.directory.ldap.People`, which BAT's roster shares, is not widened for them.

Left out: Whimsy's cross-checks against mailing list moderators and subscribers, and anything it reads
from `iclas.txt` or committee-info. The answer is kept in memory beside the comparison's, and a run that
cannot finish - no committers group, no register of podlings, a comparison that failed first - says when
and why beside the last answer it had. Like the comparison, it reports and changes nothing.

## The public files

The directory publishes the five files Whimsy publishes of LDAP, at the paths Whimsy serves them
(`app/public/`, `app/directory/public.py`): `/public/public_ldap_people.json`, `public_ldap_groups.json`,
`public_ldap_projects.json`, `public_ldap_services.json` and `public_ldap_authgroups.json`. Anybody may read
them, from any origin (`Access-Control-Allow-Origin: *`), as on Whimsy. people.apache.org, home.apache.org and
others read them in the browser, and about 1,700 clients that send no referer. Once the comparison with Whimsy's
files holds, httpd on whimsy.apache.org sends each URL here (apache/tooling-migration, phase 3).

The page `/public-files`, in the sidebar for anyone signed in (`app/client/public_files.py`), lists the five with
what each holds, when it last changed and its size, or that it is not built yet.

Each file has the shape Whimsy's generator writes (`www/roster/public_ldap_*.rb`): the same keys in the same
order, every list sorted, JSON indented by two with letters outside ASCII as themselves. Each base is read one
level deep, as Whimsy reads it: `ou=people`, `ou=groups` (the unix groups, by `memberUid`), `ou=project`,
`ou=services` and `ou=auth` (by `member`, or `memberUid` where a group has no `member`). Beside LDAP:

- **people**: the name is the public name iclas.txt gives, which Secretary records answers the directory alone
  (`GET /api/public-names`, at `secretary_records.url`; without it the people file is not built), else LDAP's `cn`; the creation date is the directory's correction where it has
  one, else LDAP's stamp as written. An account that may not log in (its `loginShell`, as Whimsy's
  `Person#banned?` reads it) is `noLogin`, without its urls and key fingerprints. `apldaptest` is left out.
- **projects**: `pmc` for a PMC's group, `officer` with the chair for a group named after a board or a President's
  committee - not an office, which Whimsy's list of committees leaves out - and `podling` with the status in the
  Incubator's register: the roster's current bodies and podlings (`app.roster.client`). A project group's people
  are its `member`s and `owner`s alone.
- **projects** and **services** leave out `apldap`, which Infra prefers not publicised; groups and auth do not.

The files are built every quarter of an hour (`app/tasks.py`) and once after the first reading of LDAP, one build at
a time. A file whose content is unchanged keeps the time it changed, which it serves as `Last-Modified`, beside an
`ETag`, so a reader that asks again gets 304. Where LDAP cannot be read every file stays as it was; where BAT or the
roster cannot, the file it feeds; and where a reading finds nothing for a file - but the groups file, as Whimsy's
generators guard them - that file. Each file built is kept in the state directory (`public/`) and read back as the
app starts, so a restart serves the last file; a file never built answers 503, never an empty file.

### The comparison with Whimsy

Before httpd on whimsy.apache.org sends a file's URL here, the file has to agree with Whimsy's copy for two weeks
(apache/tooling-directory#50). With `whimsy.url` set, the directory compares each file with
`<whimsy.url>/public/<file>` after each build (`app/directory/comparison.py`), as parsed JSON, key by key; a list is
compared whole. Without it, nothing is compared.

A difference counts once it has lasted 75 minutes (`comparison.LASTING`): Whimsy builds the projects and services
files once an hour, so a change shows in one copy before the other. A difference is one pair of values at one place:
where either value changes, its time starts again, so a roster that grows while Whimsy is an hour behind is not taken
for a difference that lasted. A place that agrees again is kept for 75 minutes, so a difference that comes and goes
still counts. A file agrees from the first comparison in which nothing has lasted, and stops agreeing when something
does. A file the directory has not built, or whose copy Whimsy does not give - no answer, one that is not 200 (a
redirect is not followed), more than 50 MB, or not JSON - is recorded as not compared: the pages then say since when
nothing has been compared, and after two and a half hours without a comparison the agreement starts again.

What is kept, in `publiccomparison`, is where the two differ - a path such as `people/<uid>/name`, with when it was
first and last seen - and never what either holds: a value can be a person's name. The pair of values is kept only as
a digest keyed for the running process, so a restart starts every difference's time again. The admin page **Comparison with Whimsy**
(`/admin/public-comparison`) lists each file's lasting differences, the first 200, and `/public-files` says for each
file whether it agrees and since when.

Every field is compared, on every deployment. On agenda-dev the names come from test data in Secretary records and
the committees and podlings from BAT's test files, so the people file's names and the projects file's `pmc`,
`officer` and `podling` differ there by design; the rest of the files comes from the Foundation's LDAP and is
compared as in production.

## How it runs

One process, `hypercorn 'app.webapp:create_app()'`, with BAT core and the roster in processes of their own. Its
configuration names where each answers (`agenda.url`, `roster.url`): it reads the roster's change log, record,
bodies and the Incubator's register over HTTP (`app/roster/client.py`, the calls of BAT's roster client the
directory makes), and checks the JWT each service signs against the keys published at its url. It signs its own
requests as `svc:directory`, with keys it publishes at `/.well-known/jwks.json`.

What it does besides answering a request is in `app/tasks.py`: the hourly catch-up on the roster's changes, the
daily check, the roster's and LDAP's pubsub topics, and its first reading of LDAP and of the roles once it serves -
not before, since the roster checks the directory's JWT against the keys the directory serves. After that first
reading it catches up on the roster's changes once, so that a change made while it was stopped is carried out then,
not at the next change or on the half hour. The first reading and the pubsub
listeners are Quart's background tasks: as the app stops, each is cancelled and waited for before the database closes,
so that nothing writes to a database that is gone.

The ids it reads a body's name as - a group's cn is the id the name has, which is not always the slug of the name
(`app/directory/dns.py`) - come from the roster's alias table, `GET /api/roster/aliases`
(apache/tooling-migration#82): the directory keeps no copy of aliases.yaml. It asks for it before it serves, with
no credential, since the route is anybody's and the directory cannot yet serve its keys; then every hour, at twenty
past (`app/alias_table.py`). It keeps the last table it read in its state directory, `aliases.json`, and starts with
that one. Where the roster does not answer, the table kept last stays in use; where none was ever kept, the
directory does not start, rather than give a body the slug of its name - `responsibleai` for `rai`.

The roles its routes check come from what it reads itself (`app/directory/roles.py`): ADMIN is a member of
`cn=infrastructure-root` or `cn=tooling`, as BAT's admins are, and SECRETARY holds the Secretary's or the Assistant
Secretary's office among the roster's current bodies - its record once it is of record, the files until then - as
BAT gives it. Both are read at its start and every hour; the admins again after each change to LDAP it hears of,
and the Secretaries after each change of the roster. A part that cannot be read keeps what was read last. The roster's topic hears of a change only where BAT publishes to
it (`pubsub.publish_url` on BAT's side): without that, a change reaches the directory at the hourly catch-up.

## Read-only

For the steps of the migration that move a write from one place to another (apache/tooling-migration#8), the
directory can be made read-only without a deployment, in either of two ways (`app/read_only.py`, taken from BAT's,
apache/tooling-agenda#1190):

- An admin sets it on `/admin/banner`, with a reason, which the directory keeps in its database (`systembanner`).
- An operator creates the file `read-only` in the state directory; its text is the reason. This works where the page
  cannot be reached, or while the database itself is copied.

While either is set, every page says so and why, and the status page says by which. A request that would change
something - any method but GET, HEAD and OPTIONS - is refused with 503 and the reason, but for the switch itself
(`/admin/banner`) and BAT's request to read LDAP again (`/api/directory/refresh`), a reading. While the file is there
the banner cannot be changed: the file is for while the database is copied. The catch-up on the roster's changes waits
at its place - one the switch meets half way stops there, and saves nothing - and the public files are not built.
LDAP is still read, and the audit holds what it finds in memory until it may write it: the last reading of each group
moves on with each reading, so a change not written then would be logged by none. The reading saved in the database
does not move on until the rows are written, so a restart loses nothing: the first reading after it finds what was
held again. Under all of this, a write to LDAP
raises, in both places the directory writes it (`write.carry_out`, `settle`). Made writable on the page, the directory
writes what the audit held and catches up at once; with the file removed, at the next reading and at the next hour or
announcement.

## Its database

`directory.db` in the state directory (`db.sqlite_db_file`): its place in the roster's changes (`rostercursor`) and
its audit log (`directoryaudit`), in `app/directory/tables.py`, migrated by `app/db/migrations`. A deployment starts
from a copy of the database BAT made, at its revision 0002 (apache/tooling-migration#8). Revision 0002 copied the
rows from BAT core's database there; here it copies nothing, and is kept so that a copied database is at head.
It cannot be undone: the way down would drop the audit log and the directory's place in the roster's changes.

A database made here has no place in the roster's changes. With LDAP configured the directory then applies none of
them (`directory.find_its_place`, at startup): from the start of the log it would carry every change the roster
ever made into LDAP again. Its place comes with BAT's copy, or is set by hand - a `rostercursor` row for
`directory`, `applied_through` the roster's newest change.

## Where it is not yet what it should be

- **A decision without an action reaches nobody.** The board records feed withholds an action whose resolution did
  not say everything it needs, so the roster does not apply it and nothing reaches LDAP.
- **Publishing waits for the secretary.** The record is published when the secretary applies the meeting, so LDAP
  follows the roster's reading of it then rather than the board.
- **Its pages are still BAT's.** The `/directory` page and the admin pages that show the directory are in BAT, which
  asks this service for what they show, until the browser can reach a service that runs apart
  (apache/tooling-agenda#1241).
- **`roster.of_record` is set twice.** The directory's copy of the roster's flag says whether a change made round it
  to a PMC's group is unexpected (`app/directory/audit.py`); it is set with the roster's own.
- **What the roster folds into a body's names is not folded here.** The alias table is the roster's (see "How it
  runs"), but a name the roster folds in from committee-info.yaml or podlings.xml is not in the table, and the
  directory does not fold it.
