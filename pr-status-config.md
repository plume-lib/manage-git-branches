# The format of `pr-status-config.json`

[`pr-status`](pr-status) (and [`cancel-blocked-ci`](cancel-blocked-ci), which
computes dependencies as `pr-status` does, and
[`cancel-stale-ci`](cancel-stale-ci), which examines the repositories that
`pr-status` reports on) reads the optional file
`pr-status-config.json` in the directory that holds the working copy
directories.  The file is hand-maintained.  It names the repositories to
report on and the documents to generate, and it records decisions and notes
that `pr-status` cannot compute from GitHub.

If the file does not exist, `pr-status` constructs a default config.  The
default config reports on each GitHub repository that at least 2 of the git
clones in the directory are clones of (or, if there is none, the one that the
most clones are clones of), and its only document is `pr-status.md`.  Clones
of a repository and of its forks are grouped by repository name, and each
group stands for the repository that the most clones in the group are clones
of.  If that repository is a fork with the same name, the default config
reports on the fork's parent instead, unless the directory holds no clone of
the parent and either the fork has an open pull request to its default branch
or GitHub does not list the fork's open pull requests.  For example, a clone
of a personal fork stands for the upstream repository, but if the directory
holds clones of `typetools/jdk` and none of `openjdk/jdk`, the default config
reports on `typetools/jdk`.  Writing
a config file is a way to choose the repositories, to name other documents,
and to record notes and decisions.

`pr-status` checks the whole file before it does anything else.  If the file
is not valid JSON or is not a valid config, `pr-status` reports every problem
that it finds, each with the config path of the value that it concerns, and
exits.  For example, a misspelled key is reported as
`repos.daikon.exclude is not a known key; did you mean "excluded"?`, and a
PR number written as a string is reported as
`repos.daikon.excluded.prs[0] is "512", not a PR number such as 527`.
Every string in the config must be on one line, because `pr-status` copies
each one into a single line of a document.

`pr-status --print-config` prints the config that `pr-status` uses, as JSON,
with the defaults filled in, and does nothing else.  If there is no config
file, it prints the default config, which can be the starting point for a
config file.  It never prints a default branch that `pr-status` reads from
GitHub, because a config that names a default branch overrides GitHub's.

## Examples

The smallest config that reports on a repository gives the repository's
name and its GitHub slug:

```json
{
  "repos": {
    "daikon": {"gh": "codespecs/daikon"}
  }
}
```

This config uses every key at the top level and several optional keys in
each repository:

```json
{
  "order": ["daikon", "fjalar"],
  "repos": {
    "daikon": {
      "gh": "codespecs/daikon",
      "clone": "daikon",
      "prefix": "daikon#",
      "label": "Daikon",
      "node_prefix": "daikon_",
      "routine_files": ["CHANGELOG.md"],
      "dormant_after_days": 365,
      "excluded": {
        "prs": [512],
        "reason": "#512 is an experiment that will not land."
      },
      "extra_dependencies": [[530, 527]],
      "extra_external_dependencies": {"530": ["codespecs/fjalar#95"]},
      "titles": {"527": "Refactor the instrumenter"},
      "labels": {"527": "instrumenter refactoring"},
      "cluster_names": {"527": "instrumenter work"},
      "unblocked_notes": {"527": "needs a review from the instrumenter's author"},
      "detail_notes": {"530": "Rebase after #527 lands."}
    },
    "fjalar": {
      "gh": "codespecs/fjalar",
      "clone": "fjalar",
      "prefix": "fjalar#",
      "label": "Fjalar",
      "node_prefix": "fjalar_"
    }
  },
  "documents": {
    "dependencies": "pr-status.md",
    "optional_sections": ["graph", "independent"],
    "unblocked": [
      {
        "file": "unblocked-prs.md",
        "title": "Unblocked PRs",
        "filter": {"unassigned_or": ["mernst"]}
      }
    ]
  },
  "directories": [
    {
      "dirs": ["daikon-old"],
      "status": "a backup of an abandoned branch",
      "relationship": "none"
    }
  ]
}
```

## The top level

The file holds a JSON object with these keys.  Only `"repos"` is required;
see the smallest config in [Examples](#examples).

* `"repos"` (required):  an object that maps each repository name, such as
  `"daikon"`, to a repository object (see below).
* `"order"` (optional):  a list of the repository names, such as
  `["daikon", "fjalar"]`.  It lists each key of `"repos"` exactly once, and
  `pr-status` reports on the repositories in this order.  The default is the
  order in which `"repos"` lists them.
* `"documents"` (optional):  an object that names the documents that
  `pr-status` generates (see below).  The default is
  `{"dependencies": "pr-status.md"}`.
* `"directories"` (optional):  a list of directory objects (see below),
  which describe directories in the "Other directories" section of the
  dependency document.  The default is `[]`.

## A repository object

A repository object describes one GitHub repository.

The repository object's key in `"repos"` is the repository's name, such as
`"daikon"`.  A repository object has no `"name"` key.

### The required key

* `"gh"`:  the repository's GitHub slug, such as `"codespecs/daikon"` (in
  general, `"ORG/REPO"`).  This is the upstream repository, whose open pull
  requests `pr-status` reports on, not a fork.  Two repositories must not
  have the same GitHub slug.

### Optional keys that identify the repository

* `"clone"`:  the path of a git clone of the repository, such as `"daikon"`
  or `"/home/me/src/daikon"`.  A relative path is relative to the directory
  that holds the config file.  `pr-merge-analysis` fetches the pull requests
  into the clone, and `pr-status` never renames or re-creates the clone.
  The default is a clone, in the directory that holds the config file, of
  the repository or of a fork of it with the same name, whose origin is on
  GitHub.  It is a clone of the repository itself if there is one; only if
  there is none does `pr-status` ask GitHub which of the clones' origins are
  forks of the repository.  Among several, it is one whose current branch
  is the default branch, because it has no branch of its own to disturb.
  If there is none, `pr-status` reports an error.
* `"prefix"`:  the text that precedes a PR number when the documents refer
  to a PR, such as `"daikon#"` (which yields "daikon#95") or `"#"` (which
  yields "#95").  The default is `"#"` if `"repos"` has one repository, and
  otherwise the repository's name followed by "#", as in `"daikon#"`.  In
  every column other than the PR column, a table of a repository's PRs
  names a PR of the same repository as "#N", as in "#95", rather than with
  the prefix.  The table determines the repository:  in such a cell, "#95"
  means PR 95 of the table's repository, even if another repository's
  prefix is `"#"`.  A reference to a PR of another configured repository
  uses that repository's prefix, as in "fjalar#95", unless that prefix is
  `"#"`; then it uses the repository's GitHub slug, as in
  "codespecs/fjalar#95".  Two repositories must not have the same prefix,
  ignoring case, so that a reference outside such a cell is unambiguous.
  `--highlight` names a PR as `REPO#N`, where `REPO` is the prefix without
  its final "#", the repository's name, or its GitHub slug, as in
  `--highlight daikon#95` or `--highlight codespecs/daikon#95`.
* `"label"`:  the repository's name as the documents show it to a reader,
  such as `"Daikon"`.  It appears in headings and list items when the
  documents report on several repositories, as in "## Unblocked PRs
  (Daikon)" and "* Daikon has these dependency clusters:".  The default is
  the repository's name.
* `"node_prefix"`:  the text that precedes a PR number in the id of the PR's
  node in the Mermaid dependency graph (the optional section `"graph"`),
  such as `"daikon_"` (which yields the
  node id `daikon_95`) or `"pr"`.  It must consist of letters, digits, and
  underscores, and two repositories must not have the same one.  The
  default is `"pr"` if `"repos"` has one repository, and otherwise the
  repository's name, with each character other than a letter, digit, or
  underscore replaced by "_", followed by "_", as in `"daikon_"`.

### Optional keys that describe the repository

* `"default_branch"`:  the branch that `pr-status` treats as the
  repository's default branch, such as `"main"`.  The default is the
  default branch that GitHub reports for the repository, so give this key
  only to override GitHub.
* `"dir_name"`:  the name that the repository's working copy directories
  start with, such as `"daikon"` in `daikon-fork-mernst-branch-fix-typo`.
  The default is the repository's name.  `pr-status` uses it to decide
  whether a directory's name matches its branch's PR, and to rename a
  directory whose name does not.
* `"dependency_keywords"`:  a list of phrases that, in a PR description,
  precede the PRs that the PR depends on, in addition to the built-in ones
  ("depends on", "depend on", "builds on", "land", and "merge").  For
  example, with `["requires"]`, the description "This requires #12."
  makes #12 a prerequisite.  Matching ignores case.  The default is `[]`.
* `"show_author"`:  true if the tables of PRs have an "Author" column, which
  gives the GitHub login of the PR's author and precedes the "Assigned to"
  column.  The default is true.  In an unblocked document, which can report
  on several repositories, the column appears unless every repository sets
  `"show_author"` to false.
* `"routine_files"`:  a list of file names, such as `["CHANGELOG.md"]`,
  whose textual conflicts the documents do not report.  Each one is a base
  name, without a directory, and it matches a file of that name in any
  directory.  The default is `[]`.  A PR that conflicts with the default
  branch only in routine files gets the note "routine files in `master`"
  (with the actual default branch) in its "Textual conflicts" cell.
* `"dormant_after_days"`:  a number of days, such as `730`, or `null`.  A PR
  is dormant if the committer date of its head commit is more than this many
  days ago.  The section "Dependency chains with conflicts", which
  `resolve-conflicts` runs `git-push-to` on, omits each dormant PR whose
  branch no PR that is not dormant is updated from, directly or
  transitively.  (A PR in or after a cycle of dependencies, or whose head
  repository has been deleted, is in no chain, so it does not keep a dormant
  PR in the chains.)  For example, if #147 is dormant and no other PR builds
  on it, the chains omit #147; if a recently updated PR #150 builds on #147,
  the chains keep both.  A dormant PR still appears in the tables of PRs, in
  the dependencies, and in the section "All dependency chains".  The
  sections "Status" and "Dependency chains with conflicts" list each dormant
  PR that the chains with conflicts would otherwise contain.  `null` makes no
  PR dormant.  The default is `730`, which is 2 years.

### Optional keys that change the dependencies

In each of these keys, a PR is given by its number, which must be an open PR
of the repository; an entry for a PR that is not open is ignored.

* `"excluded"`:  an object with these keys:
  * `"prs"`:  a list of PR numbers, such as `[512]`.  `pr-status` leaves
    each of these PRs out of the dependency analysis:  the PR appears in no
    table of PRs, in no dependency, in no generated command, and in no other
    PR's textual conflicts, and its description is not updated.  Its
    working copy directories are still working copies of an open PR:
    `pr-status` omits them from the "Other directories" section and renames
    them as it renames other PRs' working copy directories.
    `cancel-blocked-ci` does not cancel the builds of an excluded PR.
  * `"reason"` (optional):  a sentence that explains why, such as `"#512 is
    an experiment that will not land."`.  If at least one of the excluded
    PRs is open, each unblocked document has a section "Excluded by
    decision", which gives the reason or, if there is none, lists the
    excluded PRs that are open.
* `"not_prerequisites"`:  a list of PR numbers.  A PR whose branch contains
  all of the non-merge commits of one of these PRs, and their changes, does
  not depend on it for that reason.  (A branch that lacks a PR's changes, as
  when the branch merged the PR's branch and then reverted the PR's changes,
  does not depend on that PR even without this setting.  The PR's changes
  are the files that differ between the PR's branch and the merge of its
  merge bases with master and with the PRs that it builds on.  So they
  include the conflicts that the PR's merges resolve, and they omit a file
  that the PR changed and then changed back.  The branch lacks the changes
  if, for each such file, the branch's version is the same as at one of the
  branch's merge bases:  with master, or with a PR that the branch or the PR
  builds on, unless that merge base has some of the PR's own commits, which
  exclude the commits of a PR that it builds on.  Such a version is one that
  the branch could have without the PR.  So a branch lacks the changes of a
  PR that has none, such as a PR that only merges other PRs without
  conflicts, and of a PR that only reverts a change of a PR that it builds on
  or only resolves a conflict by keeping one side.)  (A PR can still depend
  on it for another reason, such as its description.)  This is useful for a
  PR whose commits other PRs include but that will not land first.
* `"extra_dependencies"`:  a list of pairs of PR numbers, such as
  `[[530, 527]]`.  The pair `[A, B]` makes PR A depend on PR B, as if A's
  description said "Land after #B."
* `"extra_external_dependencies"`:  an object that maps a PR number, as a
  string such as `"530"`, to a list of PRs in other repositories that the PR
  depends on, each given as `"ORG/REPO#N"`, such as
  `["codespecs/fjalar#95"]`.  A listed PR that is not open is ignored.

### Optional keys that change how the documents describe a PR

Each of these keys holds an object that maps a PR number, as a string such
as `"527"`, to text on one line.  The text is Markdown, except in
`"labels"`.  `pr-status` escapes each "|" in text that it puts in a table
cell, and it replaces each double quote in a label by a single quote.

* `"titles"`:  the PR's title in the documents' tables, in place of its
  title on GitHub.
* `"labels"`:  the text of the PR's node in the Mermaid dependency graph
  (the optional section `"graph"`), after the PR's reference, in place of
  the first 50 characters of its title.
* `"cluster_names"`:  a name for the dependency cluster (a connected
  component of the dependency graph) that contains the PR.  The "Dependency
  clusters" section and the comments in the Mermaid graph show it.  Any
  member of the cluster can name it; if several members do, the one with the
  smallest PR number wins.
* `"unblocked_notes"`:  a note that precedes the generated notes in the
  "Notes" cell of the PR's row in a table of unblocked PRs (one that has no
  prerequisite).  The note and the generated notes are joined by "; ", so
  write the note as a phrase, such as `"needs a review from the
  instrumenter's author"`.
* `"detail_notes"`:  a note that precedes the generated notes in the
  "Notes" cell of the PR's row in a table of blocked PRs (one that has a
  prerequisite) and in the optional section `"details"`.  The generated
  notes are sentences, so write the note as one or more sentences, such as
  `"Rebase after #527 lands."`.
* `"independent_notes"`:  a note that precedes the generated notes in the
  "Notes" cell of the PR's row in the optional section `"independent"`,
  which lists the PRs that have no prerequisite and no dependent.  Write the
  note as a phrase, as for `"unblocked_notes"`.

## The documents object

* `"dependencies"` (optional):  the file name of the dependency document,
  such as `"status.md"`.  The default is `"pr-status.md"`.  `pr-status`
  rewrites the dependency document entirely, so do not edit it by hand.
  No two documents can have the same file, and neither can a document and
  `pr-status-config.json` or `.pr-status-snapshot.json`, the file in which
  `pr-status` records what it found.
* `"optional_sections"` (optional):  a list of the optional sections that
  the dependency document includes, such as `["graph", "details"]`.  The
  default is `[]`.  Whatever order the list gives, the sections appear in a
  fixed order.  An optional section is omitted if it has nothing to show.
  The optional sections are:
  * `"graph"`:  a "Dependency graph" section, with a Mermaid graph of the
    dependencies.
  * `"details"`:  for each repository, a "Dependency details" section, with
    a table of the PRs that depend on another PR or that another PR depends
    on, giving each PR's prerequisites and why it depends on them.
  * `"prerequisites"`:  for each repository, a "Prerequisites" section,
    which lists the prerequisites that have no prerequisite of their own.
  * `"independent"`:  for each repository, an "Independent PRs" section, with
    a table of the PRs that have no prerequisite and no dependent.
* `"unblocked"` (optional):  a list of unblocked-document objects.  The
  default is `[]`.  `pr-status` rewrites each unblocked document entirely,
  so do not edit one by hand.

An unblocked document lists the open PRs that depend on no other PR.  An
unblocked-document object has these keys:

* `"file"` (required):  the document's file name, such as
  `"unblocked-prs.md"`.
* `"title"` (required):  the text of the document's "# " heading, such as
  `"Unblocked PRs"`.
* `"filter"` (optional):  which unblocked PRs the document lists:
  * `"all"`:  every unblocked PR.  This is the default.
  * `"unassigned"`:  the unblocked PRs that no one is assigned to.
  * `{"unassigned_or": [LOGIN, ...]}`:  the unblocked PRs that no one is
    assigned to or that are assigned to one of the given GitHub logins, as
    in `{"unassigned_or": ["mernst"]}`.

  With a filter other than `"all"`, the document lists the omitted PRs in a
  section "Excluded because they are assigned to someone" (or "... to
  someone else").

## A directory object

The "Other directories" section of the dependency document describes each entry
of the directory that holds the working copy directories, other than the
working copies of open PRs' branches.  `pr-status` describes most entries
automatically, such as a clone of the default branch or the working copy of
a landed PR's branch.  A directory object describes some entries by hand,
which overrides the automatic description.  It has these keys, each of which
is required:

* `"dirs"`:  a list of directory names, each relative to the directory that
  holds the working copy directories, such as `["daikon-old"]`.  The table
  omits a listed directory that does not exist or that is the working copy
  of an open PR's branch.
* `"status"`:  the text of the "Status" cell, such as `"a backup of an
  abandoned branch"`.
* `"relationship"`:  the text of the "Relationship to other branches"
  cell, such as `"none"`.
