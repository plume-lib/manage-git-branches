# shellcheck shell=sh

# Functions that determine whether the branch of a working tree was deleted in
# its remote, as `is_deleted_branch` does.
#
# `common-functions.sh` sources this file.  A script uses these functions by
# sourcing that file, which says what the script must set first.

## Usage: is_deleted_branch_tracking_refs DIRECTORY REMOTE REF
## Prints the remote-tracking refs that REMOTE's fetch refspecs, as the clone
## in DIRECTORY configures them, map REF to, one per line.  Prints nothing if
## no refspec maps REF, which is also what happens when REMOTE is a URL rather
## than the name of a configured remote:  fetching from a URL creates no
## remote-tracking ref.
##
## The variables below are prefixed with an abbreviation of this function's
## name, as `check_git_dir_is_directory`'s are, so that they cannot collide
## with a sourcing script's variables.  The pipeline that sets them also makes
## them a subshell's, in every shell that this package supports, but the
## prefix is what the guarantee rests on.
is_deleted_branch_tracking_refs() {
  git -C "$1" config --get-all "remote.$2.fetch" \
    | while IFS= read -r tracking_refs_refspec; do
      # A fetch refspec is [+]SOURCE:DESTINATION.  A "*" in SOURCE matches any
      # substring, and DESTINATION's "*" stands for what SOURCE's matched.
      # A refspec without a DESTINATION, such as the negative refspec
      # "^refs/heads/BRANCH", creates no remote-tracking ref.
      case "${tracking_refs_refspec}" in
        *:*) ;;
        *) continue ;;
      esac
      tracking_refs_refspec="${tracking_refs_refspec#+}"
      tracking_refs_source_pattern="${tracking_refs_refspec%%:*}"
      tracking_refs_destination="${tracking_refs_refspec#*:}"
      case "${tracking_refs_source_pattern}" in
        *'*'*)
          # A ref name cannot contain "*", "?", or "[", so the only pattern
          # character in SOURCE is the "*" that this case matched.
          tracking_refs_source_prefix="${tracking_refs_source_pattern%%'*'*}"
          tracking_refs_source_suffix="${tracking_refs_source_pattern#*'*'}"
          case "$3" in
            "${tracking_refs_source_prefix}"*"${tracking_refs_source_suffix}") ;;
            *) continue ;;
          esac
          tracking_refs_matched="${3#"${tracking_refs_source_prefix}"}"
          tracking_refs_matched="${tracking_refs_matched%"${tracking_refs_source_suffix}"}"
          case "${tracking_refs_destination}" in
            *'*'*)
              printf '%s%s%s\n' "${tracking_refs_destination%%'*'*}" \
                "${tracking_refs_matched}" "${tracking_refs_destination#*'*'}"
              ;;
            *) printf '%s\n' "${tracking_refs_destination}" ;;
          esac
          ;;
        *)
          if [ "$3" = "${tracking_refs_source_pattern}" ]; then
            printf '%s\n' "${tracking_refs_destination}"
          fi
          ;;
      esac
    done
}

## Usage: is_deleted_branch_was_pushed DIRECTORY REMOTE BRANCH BRANCH-REF COMMIT
## Returns 0 (true) if the clone in DIRECTORY shows that BRANCH, whose ref is
## BRANCH-REF and whose commit is COMMIT, was pushed to REMOTE.  The existence
## of a remote-tracking ref for the branch is not itself such a sign:  the ref
## may be a leftover from a different branch of the same name, which someone
## else pushed and deleted and which this clone never pruned.  A sign is a
## reflog entry that records a push.  So is a remote-tracking ref that is at
## the same commit as the branch:  even if that ref is a leftover, the remote
## had the branch's commit.  Whether the remote, or some other ref, still holds
## it is for `git-remove-branch-directory` to ask before it removes the clone,
## because a remote-tracking ref whose branch was deleted holds nothing that
## survives the clone.
is_deleted_branch_was_pushed() {
  is_deleted_branch_was_pushed_candidates="$(
    is_deleted_branch_tracking_refs "$1" "$2" "refs/heads/$3"
  )"
  is_deleted_branch_was_pushed_result=1
  # A ref name cannot contain a newline.
  is_deleted_branch_was_pushed_saved_ifs="${IFS}"
  IFS='
'
  set -f
  for is_deleted_branch_was_pushed_ref in ${is_deleted_branch_was_pushed_candidates}; do
    if [ "${is_deleted_branch_was_pushed_ref}" = "$4" ]; then
      # A fetch refspec can map the branch to itself, as the "+refs/*:refs/*"
      # that `git remote add --mirror=fetch` sets does.  The branch is
      # trivially at its own commit and its reflog is not a record of a push,
      # so such a ref is no sign that the branch was pushed.
      continue
    fi
    is_deleted_branch_was_pushed_commit="$(git -C "$1" rev-parse --verify \
      --quiet "${is_deleted_branch_was_pushed_ref}")" || continue
    if [ "${is_deleted_branch_was_pushed_commit}" = "$5" ] \
      || git -C "$1" reflog show "${is_deleted_branch_was_pushed_ref}" 2> /dev/null \
      | grep -q ': update by push$'; then
      is_deleted_branch_was_pushed_result=0
      break
    fi
  done
  set +f
  IFS="${is_deleted_branch_was_pushed_saved_ifs}"
  return "${is_deleted_branch_was_pushed_result}"
}

## Usage: is_deleted_branch_pushed_from DIRECTORY TRACKING-REF BRANCH-REF
## Returns 0 (true) if a reflog entry of TRACKING-REF, a remote-tracking ref
## of the clone in DIRECTORY such as "refs/remotes/origin/OTHER", records a
## push of the commit that BRANCH-REF, a local branch's ref such as
## "refs/heads/BRANCH", held at the time of the push.  Returns 1 (false)
## otherwise, including when either ref has no reflog.
##
## A push entry alone does not show which branch was pushed.  This clone
## might have pushed OTHER from a local branch OTHER, and BRANCH might have
## started from OTHER later.  Then BRANCH held no commit at the time of the
## push, or held another commit.  Reflog times have a resolution of one
## second, so BRANCH counts as holding the commit that the newest of its
## entries no later than the push's second gives it.
is_deleted_branch_pushed_from() {
  {
    git -C "$1" reflog show --date=unix --format='push %gd %H %gs' "$2" \
      2> /dev/null
    git -C "$1" reflog show --date=unix --format='branch %gd %H' "$3" \
      2> /dev/null
  } | awk '
    # The second field is REF@{TIME}, such as "x@{1700000000}".  A ref name
    # cannot contain "@{".
    {
      time = $2
      sub(/.*@\{/, "", time)
      sub(/\}$/, "", time)
    }
    $1 == "push" && / update by push$/ {
      push_count++
      push_time[push_count] = time + 0
      push_commit[push_count] = $3
    }
    # `git reflog show` prints the newest entry first.
    $1 == "branch" {
      branch_count++
      branch_time[branch_count] = time + 0
      branch_commit[branch_count] = $3
    }
    END {
      for (p = 1; p <= push_count; p++) {
        held = ""
        held_time = -1
        for (b = 1; b <= branch_count; b++) {
          # A tie keeps the entry that is listed first, the newer one.
          if (branch_time[b] <= push_time[p] && branch_time[b] > held_time) {
            held = branch_commit[b]
            held_time = branch_time[b]
          }
        }
        if (held == push_commit[p]) {
          exit 0
        }
      }
      exit 1
    }
  '
}

## Usage: is_deleted_branch_own_refs DIRECTORY REMOTE BRANCH MERGE-REFS
## Prints, one per line, each ref of MERGE-REFS that is BRANCH's own ref in
## REMOTE, rather than another branch's, as far as the clone in DIRECTORY
## shows.  MERGE-REFS is the value of `branch.BRANCH.merge`, which names refs in
## REMOTE, one per line, such as "refs/heads/BRANCH".
##
## Git sets `branch.BRANCH.merge` to another branch's ref when
## `git checkout -b BRANCH REMOTE/OTHER` starts BRANCH from OTHER, by default,
## and then OTHER is someone else's branch, whose deletion says nothing about
## BRANCH.  Git sets it so only if a fetch refspec of REMOTE maps
## "refs/heads/OTHER" to the remote-tracking ref that BRANCH started from.
## So a ref "refs/heads/OTHER", where OTHER is not BRANCH, is BRANCH's own if
## no fetch refspec maps it to a remote-tracking ref, as in a clone that
## `git clone --single-branch` made or when REMOTE is a URL.  Otherwise it is
## BRANCH's own only if a reflog entry of the remote-tracking ref records a
## push of BRANCH, as `git push -u REMOTE BRANCH:OTHER` leaves; see
## `is_deleted_branch_pushed_from`.  A remote-tracking ref at BRANCH's commit
## is no sign either way:  BRANCH starts at OTHER's commit.
##
## Every other ref is BRANCH's own:  "refs/heads/BRANCH", and a ref outside
## refs/heads/, such as "refs/tags/v1", which no command but `git config`
## sets as an upstream ref.
##
## The variables below are prefixed with an abbreviation of this function's
## name, as `is_deleted_branch_tracking_refs`'s are, so that they cannot
## collide with a sourcing script's variables.
is_deleted_branch_own_refs() {
  own_refs_saved_ifs="${IFS}"
  # A ref name cannot contain a newline.
  IFS='
'
  set -f
  for own_refs_ref in $4; do
    case "${own_refs_ref}" in
      "refs/heads/$3") ;;
      refs/heads/*)
        own_refs_tracking_refs="$(is_deleted_branch_tracking_refs "$1" "$2" \
          "${own_refs_ref}")"
        if [ -n "${own_refs_tracking_refs}" ]; then
          for own_refs_tracking_ref in ${own_refs_tracking_refs}; do
            if is_deleted_branch_pushed_from "$1" "${own_refs_tracking_ref}" \
              "refs/heads/$3"; then
              printf '%s\n' "${own_refs_ref}"
              break
            fi
          done
          continue
        fi
        ;;
      *) ;;
    esac
    printf '%s\n' "${own_refs_ref}"
  done
  set +f
  IFS="${own_refs_saved_ifs}"
}

## Usage: remote_location DIRECTORY REMOTE
## Prints the location of the repository that REMOTE names in DIRECTORY.
## REMOTE is a remote of the clone in DIRECTORY, or a URL or a pathname, which
## git accepts in place of a remote's name.  The location is that of the URL
## that REMOTE resolves to; see `url_location`.  `git ls-remote --get-url`
## resolves REMOTE, applying `url.*.insteadOf` rewriting as a query would.
##
## Prints nothing if git cannot resolve REMOTE, or if REMOTE resolves to a
## pathname that names no directory.  Git takes a name that is not a remote's
## to be a pathname, so this includes a misspelled remote name, unless
## DIRECTORY contains a directory of that name.
remote_location() {
  remote_location_url="$(git -C "$1" ls-remote --get-url "$2" 2> /dev/null)" \
    || return 0
  url_location "$1" "${remote_location_url}"
}

## Usage: url_location DIRECTORY URL
## Prints the location of the repository that URL, as git would use it in
## DIRECTORY, names.  The location is URL itself or, for a pathname, the
## physical path of the directory that it names.  A `file://` URL is a URL,
## because git reaches the repository through another transport than for its
## pathname.
##
## A pathname is resolved in DIRECTORY, as git resolves it, so two directories
## that both say "../upstream.git" do not name one repository.  A pathname
## that begins with "~" is not relative to DIRECTORY, and its location is the
## pathname itself.
##
## Prints nothing if URL is empty, or if it is a pathname that names no
## directory.
url_location() {
  url_location_url="$2"
  case "${url_location_url}" in
    '') return 0 ;;
    '~'*)
      printf '%s\n' "${url_location_url}"
      return 0
      ;;
  esac
  if ! is_pathname "${url_location_url}"; then
    printf '%s\n' "${url_location_url}"
    return 0
  fi
  case "${url_location_url}" in
    /*) url_location_path="${url_location_url}" ;;
    *) url_location_path="$1/${url_location_url}" ;;
  esac
  # Unlike the `physical_path` calls in `is_deleted_branch`, which explain the
  # failure that they let through, this one is expected to fail:  a remote that
  # names a pathname that no longer exists is an ordinary reason to have no
  # location.  Discard `cd`'s diagnostic, which would name the pathname with no
  # hint of what asked about it.
  physical_path "${url_location_path}" 2> /dev/null || true
}

## Usage: is_pathname URL
## Returns 0 if URL, a location of a repository that git accepts, such as
## "../proj" or "git@github.com:org/proj.git", is a pathname, and returns 1
## if it is a URL.  Git reads a string as a URL if it has a scheme, such as
## "https://" or "file://", and as an scp-style URL if a colon precedes its
## first slash.
is_pathname() {
  case "$1" in
    *://*) return 1 ;;
    *:*)
      case "${1%%:*}" in
        */*) ;;
        *) return 1 ;;
      esac
      ;;
  esac
  return 0
}

## Usage: repository_key DIRECTORY REMOTE
## Prints a key for the repository that REMOTE names in DIRECTORY, as
## `url_key` does for the URL that `git ls-remote --get-url` resolves REMOTE
## to.  Prints nothing if REMOTE has no location (see `remote_location`).
repository_key() {
  repository_key_url="$(git -C "$1" ls-remote --get-url "$2" 2> /dev/null)" \
    || return 0
  url_key "$1" "${repository_key_url}"
}

## Usage: remote_urls DIRECTORY REMOTE [--push]
## Prints, one per line, the URLs that the clone in DIRECTORY fetches from, or
## with --push pushes to, for REMOTE, which is the name of a remote, a URL or a
## pathname (which git accepts in place of a remote's name), or empty.  A
## remote's push URLs are those that `remote.<name>.pushurl` and
## `url.<base>.pushInsteadOf` set, if they set any.  A URL or a pathname is
## rewritten by `url.<base>.insteadOf`, as `git ls-remote --get-url` rewrites
## it, but not by `url.<base>.pushInsteadOf`, although `git push` applies that
## too.
remote_urls() {
  if is_remote_name "$1" "$2"; then
    git -C "$1" remote get-url ${3:+"$3"} --all "$2" 2> /dev/null
  elif [ -n "$2" ]; then
    git -C "$1" ls-remote --get-url "$2" 2> /dev/null
  fi
}

## Usage: push_keys DIRECTORY
## Prints, one per line and sorted, the repository keys (see `url_key`) of the
## URLs that `git push` in DIRECTORY would push a branch with no configuration
## to; see `push_remote` and `remote_urls`.  Prints nothing if DIRECTORY
## determines no remote for such a branch.
push_keys() {
  push_keys_remote="$(push_remote "$1" '')"
  if [ -n "${push_keys_remote}" ]; then
    remote_urls "$1" "${push_keys_remote}" --push | url_keys "$1" | sort -u
  fi
}

## Usage: url_keys DIRECTORY
## Reads URLs, one per line, and prints the key (see `url_key`) of each that
## has one, as git would use it in DIRECTORY.
url_keys() {
  while IFS= read -r url_keys_url; do
    url_key "$1" "${url_keys_url}"
  done
}

## Usage: url_key DIRECTORY URL
## Prints a key for the repository that URL names in DIRECTORY, which is its
## location (see `url_location`) with each URL put in one form, so that two
## spellings of one repository's URL, such as `git@github.com:org/proj.git` and
## `https://github.com/org/proj`, have the same key.  The form is the host, in
## lower case, and the path, without a scheme, a user, or a trailing "/" or
## ".git".  A port is part of the host, except the default port of the scheme,
## which names the same repository as no port.  The path is in lower case too
## for a host that ignores the case of its paths, and only for such a host,
## because two paths that differ only in case might name different repositories.
## A physical path is its own key, and a `file://` URL has the key of its
## pathname.  Prints nothing if URL has no location.
url_key() {
  case "$2" in
    file:///*) url_key_location="$(url_location "$1" "${2#file://}")" ;;
    *) url_key_location="$(url_location "$1" "$2")" ;;
  esac
  case "${url_key_location}" in
    '') return 0 ;;
    # A physical path, or a pathname that is not relative to a directory.
    /* | '~'*)
      printf '%s\n' "${url_key_location}"
      return 0
      ;;
  esac
  # One process puts the URL in its form; the URL is one with a scheme or an
  # scp-style URL, `[user@]host:path`.
  printf '%s\n' "${url_key_location}" | awk '{
    url = $0
    scheme = ""
    if (match(url, /^[A-Za-z][A-Za-z0-9+.-]*:\/\//)) {
      scheme = tolower(substr(url, 1, RLENGTH - 3))
      url = substr(url, RLENGTH + 1)
    }
    sub(/^[^@\/]*@/, "", url)
    if (scheme == "") {
      split_at = index(url, ":")
      host = substr(url, 1, split_at - 1)
      path = "/" substr(url, split_at + 1)
    } else {
      split_at = index(url, "/")
      if (split_at == 0) {
        host = url
        path = ""
      } else {
        host = substr(url, 1, split_at - 1)
        path = substr(url, split_at)
      }
      if (match(host, /:[0-9]+$/)) {
        port = substr(host, RSTART + 1)
        if ((port == "22" && (scheme == "ssh" || scheme == "git+ssh" || scheme == "ssh+git")) \
          || (port == "9418" && scheme == "git") || (port == "80" && scheme == "http") \
          || (port == "443" && scheme == "https")) {
          host = substr(host, 1, RSTART - 1)
        }
      }
    }
    sub(/\/*$/, "", path)
    sub(/\.git$/, "", path)
    host = tolower(host)
    if (host == "github.com") {
      path = tolower(path)
    }
    print host path
  }'
}

## The answers that remotes have already given this file, so that one
## `git ls-remote --heads` answers for every directory that asks the same
## remote the same way.  In this package's workflow, every `REPO-branch-*`
## directory of one project is a clone of one upstream repository, so a scan
## of twenty of them asked twenty times what one query answers.
##
## The memory lasts as long as the process that sourced this file, which is
## one run of one command.  A scan therefore sees one snapshot of each remote,
## rather than a remote that may change under it as the scan proceeds.
##
## ${remote_heads_keys} holds one key per remembered answer, in the order the
## answers arrived; a key's line number is the index of the variable that
## holds that answer.  A shell has no associative array, and an answer holds
## newlines, so it cannot go in a list of its own.
remote_heads_keys=''
remote_heads_answers=0

## Usage: remote_heads_key DIRECTORY REMOTE
## Prints a key that two directories share exactly when one `git ls-remote`
## can answer for both of them.  Prints nothing if no such key applies, in
## which case the caller must ask its own question.
##
## Four things decide it.  One is the location that REMOTE resolves to (see
## `remote_location`), which is what determines whether two queries ask the
## same repository -- not whether the directories share a repository, and not
## what they call the remote.  Two spellings of one repository's URL, which
## `repository_key` equates, are different queries:  they reach the repository
## through different transports and credentials, which might be told
## different branches or might fail differently.
##
## Another is the SSH configuration, because `git_batch_ssh` takes
## `core.sshCommand` and `ssh.variant` from the directory it is given:  two
## directories that resolve one URL but reach it through different SSH
## commands are asking different questions, and must not share an answer.
##
## Another is `remote.<name>.uploadpack`, which names the program that git
## runs at the far end to list the refs.  Two directories that resolve one URL
## but run different programs there can both succeed and yet be told different
## branches -- the program is free to serve any repository at all -- so they
## too are asking different questions.  Git applies this setting only to a
## REMOTE that is the name of a remote, and a lookup for a REMOTE given as a
## URL or a pathname finds nothing, which is the same answer.
##
## The last is every other setting that can put something other than the named
## repository at the far end.  `remote.<name>.vcs` names a remote helper that
## answers in place of git's own transport; a proxy (`remote.<name>.proxy`,
## `http.proxy` and its per-URL forms, `core.gitProxy`) relays the query to
## whatever it likes; a credential helper (`credential.helper` and its per-URL
## forms) decides whose view of the refs comes back.  Each of these is
## `uploadpack` again:  two directories that resolve one URL but differ here
## can both succeed and be told different branches, so each belongs in the
## key.  The per-URL forms have names that this function cannot predict, and
## values that can repeat, so take the `http.*`, `credential.*` and
## `core.gitProxy` configuration whole rather than by name.
##
## A REMOTE that has no location, or a key that contains a newline (which the
## list of keys could not hold), yields no key at all:  a query that is not
## shared is always correct, merely slower.
remote_heads_key() {
  remote_heads_key_location="$(remote_location "$1" "$2")"
  if [ -z "${remote_heads_key_location}" ]; then
    return 0
  fi
  remote_heads_key_command="${GIT_SSH_COMMAND:-$(git -C "$1" config --get core.sshCommand || true)}"
  remote_heads_key_variant="${GIT_SSH_VARIANT:-$(git -C "$1" config --get ssh.variant || true)}"
  # A REMOTE that is a pathname or a URL can make a name that `git config`
  # rejects as malformed, which is no more than "this directory sets nothing
  # of the sort for this remote"; discard the diagnostic that says so.
  remote_heads_key_uploadpack="$(git -C "$1" config --get \
    "remote.$2.uploadpack" 2> /dev/null || true)"
  remote_heads_key_vcs="$(git -C "$1" config --get "remote.$2.vcs" \
    2> /dev/null || true)"
  remote_heads_key_proxy="$(git -C "$1" config --get "remote.$2.proxy" \
    2> /dev/null || true)"
  # The settings whose own names hold a URL, which no fixed list would find.
  # `git config` prints one per line; fold the newlines into tabs, because a
  # key is one line.  A directory that sets none of them prints nothing and
  # exits nonzero, which is not an error here.
  remote_heads_key_relays="$(git -C "$1" config --get-regexp \
    '^(http\.|credential\.|core\.gitproxy$)' 2> /dev/null | tr '\n' '\t')" \
    || remote_heads_key_relays=''
  remote_heads_key_key="$(printf '%s\t%s\t%s\t%s\t%s\t%s\t%s' \
    "${remote_heads_key_location}" "${remote_heads_key_command}" \
    "${remote_heads_key_variant}" "${remote_heads_key_uploadpack}" \
    "${remote_heads_key_vcs}" "${remote_heads_key_proxy}" \
    "${remote_heads_key_relays}")"
  case "${remote_heads_key_key}" in
    *'
'*) return 0 ;;
  esac
  printf '%s\n' "${remote_heads_key_key}"
}

## Usage: remote_heads DIRECTORY REMOTE KEY
## Asks REMOTE, in DIRECTORY, for its branches, and returns the status of
## `git ls-remote --heads`:  0 if the remote answered, nonzero if it could not
## be asked.  Sets ${remote_heads_output} to what the remote said, which is
## one "SHA<TAB>refname" line per branch, and ${remote_heads_error} to what
## git printed on standard error, which says why the remote could not be
## asked when it could not.
##
## With a nonempty KEY, from `remote_heads_key`, an answer is remembered under
## that key and a later call with the same key returns it without asking
## again.  The result is one query per remote URL rather than one per
## directory.
##
## Only an answer is remembered; a failed query is made again by the next
## directory that asks.  A key names the settings that decide what is asked,
## not the directory, yet a query can still fail for a reason that belongs to
## the directory it ran in -- a clone that cannot be read, or a setting such
## as `protocol.*.allow` that forbids the query without changing what it would
## ask.  Remembering such a failure for the whole group would let one broken
## directory answer for its healthy siblings, which is how this scan reports
## nothing at all; remembering it until some fixed number of retries is spent
## only raises the number of broken directories that it takes to do so.  The
## price is that a remote that nothing can reach is asked once per directory,
## so such a group waits for one connection attempt per directory to time out
## rather than for one.  A scan that is slow when the network is down is
## better than a scan that is wrong when a directory is.
##
## The answer is returned in a variable rather than printed, because a caller
## that captured the output with `$(...)` would run this function in a
## subshell and lose what it remembered.
##
## `--heads`, rather than a pattern per branch:  one answer serves any number
## of questions, with no chunking and no command-line length limit.
remote_heads() {
  remote_heads_error=''
  if [ -n "$3" ]; then
    remote_heads_index="$(printf '%s\n' "${remote_heads_keys}" \
      | grep -n -x -F -- "$3" | head -n 1)"
    remote_heads_index="${remote_heads_index%%:*}"
    if [ -n "${remote_heads_index}" ]; then
      eval "remote_heads_output=\${remote_heads_output_${remote_heads_index}}"
      return 0
    fi
  fi
  if git_batch_ssh_capture "$1" ls-remote --heads "$2"; then
    remote_heads_status=0
  else
    remote_heads_status="$?"
  fi
  # shellcheck disable=SC2154 # set by `git_batch_ssh_capture`, in common-functions.sh
  remote_heads_output="${git_batch_ssh_capture_output}"
  # shellcheck disable=SC2154 # set by `git_batch_ssh_capture`, in common-functions.sh
  remote_heads_error="${git_batch_ssh_capture_error}"
  if [ -n "$3" ] && [ "${remote_heads_status}" -eq 0 ]; then
    remote_heads_answers=$((remote_heads_answers + 1))
    remote_heads_keys="${remote_heads_keys}$3
"
    eval "remote_heads_output_${remote_heads_answers}=\${remote_heads_output}"
  fi
  return "${remote_heads_status}"
}

## Usage: branch_targets DIRECTORY REMOTE
## Prints, one per line, what to give `git ls-remote` in DIRECTORY so that it
## lists the branches of each repository where a branch of REMOTE can be:
## each repository that `git push` to REMOTE updates, and the repository that
## REMOTE fetches from.  REMOTE is the name of a remote of the clone in
## DIRECTORY, or a URL or a pathname, which git accepts in place of a remote's
## name.  Prints REMOTE alone if each URL that `git push` uses for REMOTE (see
## `remote_urls`) has the repository key (see `url_key`) of the URL that
## `git ls-remote REMOTE` asks.  Otherwise prints each push URL and then
## REMOTE.
##
## `git ls-remote REMOTE` asks the remote's fetch URL, but a branch exists in
## a remote because someone pushed it there.  A clone that fetches from an
## upstream repository and pushes to a fork, by setting
## `remote.<name>.pushurl`, has its own branches in the fork, and the upstream
## repository lacks them.  The fetch repository is asked too, because a
## branch that `git checkout --track` or `git clone -b` set up from an
## upstream branch has never been pushed to the fork, and it is live as long
## as the upstream repository has it.
##
## Printing REMOTE alone when the push goes to the repository that the fetch
## URL names keeps the settings that apply only to a named remote, such as
## `remote.<name>.uploadpack` and `remote.<name>.proxy`, and the fetch URL's
## transport, which needs none of the credentials that pushing does.  For
## example, `url.<base>.pushInsteadOf` commonly maps an HTTPS URL to an SSH
## URL of the same repository.
##
## A push URL that `remote.<name>.pushurl` sets is printed as that setting
## holds it, before any rewriting.  `git push` rewrites it by
## `url.<base>.insteadOf` once, and so does `git ls-remote`; a URL that was
## rewritten already could be rewritten again, if it starts with some other
## `url.<base>.insteadOf` value, and name a repository that `git push` does
## not update.  A push URL that `url.<base>.pushInsteadOf` makes from the
## fetch URL has no form that `git ls-remote` rewrites into it, so it is
## printed rewritten, and the double rewriting can still happen to it.
branch_targets() {
  branch_targets_urls="$(remote_urls "$1" "$2" --push)"
  branch_targets_fetch_key="$(repository_key "$1" "$2")"
  # Prints "differ" if some push URL names another repository.  The loop runs
  # in a subshell, so it reports through its output rather than a variable.
  branch_targets_differ="$(printf '%s\n' "${branch_targets_urls}" \
    | while IFS= read -r branch_targets_url; do
      [ -n "${branch_targets_url}" ] || continue
      if [ "$(url_key "$1" "${branch_targets_url}")" != "${branch_targets_fetch_key}" ]; then
        echo differ
        break
      fi
    done)"
  if [ -n "${branch_targets_differ}" ]; then
    if is_remote_name "$1" "$2"; then
      branch_targets_configured="$(git -C "$1" config --get-all \
        "remote.$2.pushurl" 2> /dev/null || true)"
      if [ -n "${branch_targets_configured}" ]; then
        branch_targets_urls="${branch_targets_configured}"
      fi
    fi
    printf '%s\n' "${branch_targets_urls}"
  fi
  printf '%s\n' "$2"
}

## Usage: remote_has_ref DIRECTORY TARGET REF...
## Asks TARGET (a remote's name, a URL, or a pathname, such as one that
## `branch_targets` prints), in DIRECTORY, whether TARGET has any of the refs
## REF..., such as "refs/heads/feature".  Returns 0 if TARGET has one of them, 1 if TARGET has
## none of them, and 2 if TARGET could not be asked (say, the network is down).
## Sets ${remote_has_ref_heads}, when this returns 0, to lines
## "SHA<TAB>refname" that TARGET listed, among which is one for each REF that
## TARGET has, and to the empty string otherwise.  Sets
## ${remote_has_ref_error}, when this returns 2, to what git printed on
## standard error, which says why TARGET could not be asked, and to the empty
## string otherwise.
##
## A `git ls-remote --heads` of TARGET answers for every REF under
## refs/heads/, and one such query answers for every directory that asks the
## same remote the same way (see `remote_heads`) -- which, in this package's
## workflow, is every branch directory of one project.  A REF outside
## refs/heads/, as `branch.BRANCH.merge` can name, is not in that listing, so
## a directory that asks about one asks its own question.
remote_has_ref() {
  remote_has_ref_dir="$1"
  remote_has_ref_target="$2"
  shift 2
  remote_has_ref_heads=''
  remote_has_ref_error=''
  remote_has_ref_key=''
  remote_has_ref_shared=1
  for remote_has_ref_ref in "$@"; do
    case "${remote_has_ref_ref}" in
      refs/heads/?*) ;;
      *) remote_has_ref_shared=0 ;;
    esac
  done
  if [ "${remote_has_ref_shared}" -eq 1 ]; then
    remote_has_ref_key="$(remote_heads_key "${remote_has_ref_dir}" \
      "${remote_has_ref_target}")"
  fi
  if [ -n "${remote_has_ref_key}" ]; then
    if ! remote_heads "${remote_has_ref_dir}" "${remote_has_ref_target}" \
      "${remote_has_ref_key}"; then
      remote_has_ref_error="${remote_heads_error}"
      return 2
    fi
    # Each line of the listing is "SHA<TAB>refname".
    remote_has_ref_listed="$(printf '%s\n' "${remote_heads_output}" | cut -f 2)"
    for remote_has_ref_ref in "$@"; do
      if printf '%s\n' "${remote_has_ref_listed}" \
        | grep -q -x -F -- "${remote_has_ref_ref}"; then
        remote_has_ref_heads="${remote_heads_output}"
        return 0
      fi
    done
    return 1
  fi

  # `git ls-remote --exit-code` exits with status 2 if no matching ref exists.
  # `git_batch_ssh` disables the interactive prompts that would otherwise
  # block this query forever.
  #
  # Ask in a condition rather than assigning `$?` after a standalone command,
  # which would abort a caller that runs under `set -e` -- and would do so in
  # the very case that `is_deleted_branch` exists to report, since a deleted
  # branch is what makes the command exit nonzero.
  if git_batch_ssh_capture "${remote_has_ref_dir}" \
    ls-remote --exit-code "${remote_has_ref_target}" "$@"; then
    remote_has_ref_status=0
  else
    remote_has_ref_status="$?"
  fi
  case "${remote_has_ref_status}" in
    0)
      remote_has_ref_heads="${git_batch_ssh_capture_output}"
      return 0
      ;;
    2) return 1 ;;
    *)
      remote_has_ref_error="${git_batch_ssh_capture_error}"
      return 2
      ;;
  esac
}

## Usage: is_build_output_name DIRECTORY
## Returns 0 (true) if the last component of DIRECTORY, a directory's
## pathname such as `./project/.venv` or a directory's name such as `.venv`,
## is the name of a directory of Python build output:  `.venv`, a virtual
## environment, or a name that ends in `.egg-info`, such as
## `myproject.egg-info`, which holds package metadata.  Such a directory holds
## no branch directory and no work, except as `holds_no_checkout` tests.
## This function does not extract the last component of DIRECTORY, which is
## slow in `dash`; see `examine_directory` in git-orphaned-branches.
is_build_output_name() {
  case "$1" in
    '.venv' | */.venv | *.egg-info) return 0 ;;
  esac
  return 1
}

## Usage: holds_no_checkout DIRECTORY
## Returns 0 (true) if a directory DIRECTORY holds no version-control
## checkout:  that is, if nothing in DIRECTORY, at any depth, is named `.git`,
## `.hg`, `.svn`, or `.bzr`.  Returns 1 (false) if the user cannot read some
## directory in DIRECTORY, which might hold a checkout.
##
## `find` writes newline-separated text, which cannot represent a file name
## that contains a newline, but this function needs only whether `find` wrote
## anything, which such a name does not obscure.
holds_no_checkout() {
  holds_no_checkout_found="$(find "$1" \( -name .git -o -name .hg -o -name .svn \
    -o -name .bzr \) -prune -print 2> /dev/null)" || return 1
  [ -z "${holds_no_checkout_found}" ]
}

## Usage: only_leftovers DIRECTORY
## Returns 0 (true) if DIRECTORY holds nothing but leftovers:  files and
## directories that tools other than git create in a working tree and that
## remain after the working tree itself is gone.  A leftover is one of these:
##  * an Eclipse `.project` file, which is a regular file;
##  * a directory of Python build output that holds no version-control
##    checkout, as `holds_no_checkout` tests:  either a Python virtual environment, which is a directory named `.venv`,
##    or Python package metadata, which is a directory whose name ends in
##    `.egg-info`, such as `myproject.egg-info`.
## That is, every entry of DIRECTORY is a leftover or is a directory that
## itself holds nothing but leftovers.  A directory that holds nothing at all
## satisfies this, which is what lets an empty subdirectory -- such as the
## `bin` that Eclipse makes for a project's build output -- count as nothing.
##
## Such a directory's contents are build output, which a build re-creates, so
## they need not be leftovers themselves.  Nor need they belong to the user:
## a container that runs as root creates them owned by root, and they are
## what remains when the user's `rm -rf` of a branch directory cannot remove
## them.  A `.venv` or `*.egg-info` directory that holds a version-control
## checkout is not a leftover, because `pip install -e git+URL#egg=NAME`
## clones a repository into `.venv/src/`, and that clone can hold unpushed
## work.
##
## This says only what is in DIRECTORY; the caller decides what that means.
## A directory that holds nothing satisfies this test only vacuously, so the
## variable `only_leftovers_found` is set to a nonempty value if at least one
## leftover was seen, and is left alone otherwise.  A caller that
## distinguishes a tree of leftovers from a tree of nothing -- as
## `is_leftover_tree` does -- sets that variable to the empty string before
## the call and tests it after.  A shell function has no local variables, so
## the recursive calls below all set the one variable, and it therefore
## reports about the whole tree.
##
## A symbolic link is content, whether it names a directory, a file, or
## nothing:  it is never a leftover, and it is not descended into.  Following
## one that names an ancestor would not terminate, and a link is something
## that the user put there.
##
## `find` would be simpler, but `find` communicates through newline-separated
## text, which cannot represent a file name that contains a newline, whereas
## the globs and the positional parameters below can hold any file name.
##
## The entries that remain to be examined are held in the positional
## parameters, which a shell makes local to a function call, so the recursive
## call below gets its own and this call's are intact when it returns.  A
## `for` loop over a variable could not recurse, because a shell function has
## no local variables.
only_leftovers() {
  # In a directory that cannot be listed (but can be searched, such as one with
  # mode 711), every glob below expands to nothing, which is indistinguishable
  # from an empty directory.  Do not claim that such a directory holds nothing.
  if [ ! -r "$1" ]; then
    return 1
  fi
  set -- "$1"/* "$1"/.*
  while [ "$#" -gt 0 ]; do
    case "${1##*/}" in
      '.' | '..')
        shift
        continue
        ;;
      '.project')
        # A *directory* named `.project` can hold anything, so leave it to the
        # test below, which descends into it like any other directory.
        if [ -f "$1" ] && [ ! -L "$1" ]; then
          only_leftovers_found=1
          shift
          continue
        fi
        ;;
    esac
    # A *file* with the name of a directory of build output can hold anything,
    # so leave it to the test below, which treats it as content.
    if is_build_output_name "$1" && [ -d "$1" ] && [ ! -L "$1" ]; then
      if ! holds_no_checkout "$1"; then
        return 1
      fi
      only_leftovers_found=1
      shift
      continue
    fi
    # When a pattern matches nothing, the shell leaves it unexpanded.  Such a
    # pathname names no entry, so it is not content.
    if [ ! -e "$1" ] && [ ! -L "$1" ]; then
      shift
      continue
    fi
    if [ ! -d "$1" ] || [ -L "$1" ] || ! only_leftovers "$1"; then
      return 1
    fi
    shift
  done
  return 0
}

## Usage: is_leftover_tree DIRECTORY
## Returns 0 (true) if a directory DIRECTORY holds nothing but leftovers, as
## `only_leftovers` tests, and holds at least one leftover.
##
## `only_leftovers` is satisfied by a directory that holds nothing at all, and
## a tree of nothing but empty directories is not evidence of a working tree
## that a branch directory once held.  The leftover need not be in DIRECTORY
## itself:  a branch whose Eclipse projects were all below its top level, such
## as a `java/lib` that Eclipse knew as a project, leaves its metadata there
## and none at the top.
is_leftover_tree() {
  only_leftovers_found=
  only_leftovers "$1" && [ -n "${only_leftovers_found}" ]
}

## Usage: warn_cannot_list_branches REMOTE DIRECTORY ERROR
## Prints, on standard error, that the branches of a remote REMOTE of the
## working tree DIRECTORY cannot be listed, followed by ERROR, indented, if it
## is nonempty.  ERROR is what the git command that tried to list them printed
## on standard error, such as "Host key verification failed.".  REMOTE is a
## remote's name, a URL, or a pathname; the warning names a URL without its
## user name and password (see `url_without_userinfo`), which can hold a
## token, such as "https://user:token@github.com/org/proj.git".
##
## ERROR is printed only the first time that it is seen.  When a later call
## has the same ERROR, the warning instead names the directory whose warning
## printed it.  A scan of many directories, such as `git-orphaned-branches`
## performs, fails the same way in each of them when the network is down, and
## git's error is several lines long.
##
## ${warn_cannot_list_branches_count} is the number of distinct errors
## printed; the variables `warn_cannot_list_branches_error_N` and
## `warn_cannot_list_branches_dir_N` hold the Nth of them and the directory
## whose warning printed it.  A shell has no associative array.
warn_cannot_list_branches_count=0
warn_cannot_list_branches() {
  warn_cannot_list_branches_remote="$(url_without_userinfo "$1")"
  if [ -z "$3" ]; then
    echo "${SCRIPT_NAME}: cannot list branches of remote ${warn_cannot_list_branches_remote} for $2" >&2
    return 0
  fi
  warn_cannot_list_branches_seen=''
  warn_cannot_list_branches_index=1
  while [ "${warn_cannot_list_branches_index}" -le "${warn_cannot_list_branches_count}" ]; do
    eval "warn_cannot_list_branches_seen=\${warn_cannot_list_branches_error_${warn_cannot_list_branches_index}}"
    if [ "${warn_cannot_list_branches_seen}" = "$3" ]; then
      eval "warn_cannot_list_branches_seen=\${warn_cannot_list_branches_dir_${warn_cannot_list_branches_index}}"
      echo "${SCRIPT_NAME}: cannot list branches of remote ${warn_cannot_list_branches_remote} for $2, for the same reason as for ${warn_cannot_list_branches_seen}" >&2
      return 0
    fi
    warn_cannot_list_branches_index=$((warn_cannot_list_branches_index + 1))
  done
  warn_cannot_list_branches_count=$((warn_cannot_list_branches_count + 1))
  eval "warn_cannot_list_branches_error_${warn_cannot_list_branches_count}=\$3"
  eval "warn_cannot_list_branches_dir_${warn_cannot_list_branches_count}=\$2"
  echo "${SCRIPT_NAME}: cannot list branches of remote ${warn_cannot_list_branches_remote} for $2:" >&2
  # Indent only nonempty lines, so that a blank line gets no trailing spaces.
  printf '%s\n' "$3" | sed -e 's/^./  &/' >&2
}

## Usage: is_deleted_branch DIRECTORY
## Tests whether DIRECTORY is on a branch that was deleted in its remote, and
## returns the status that the `is-deleted-branch` command documents:  0 if
## the branch was deleted in its remote or if DIRECTORY is the leftover of
## such a branch's directory, 1 if the branch still exists in its remote, 2 if
## DIRECTORY is not the top level of a working tree, and 3 if the question
## cannot be answered.  That command is a wrapper around this function, and
## its documentation is the documentation of this answer.
##
## Also sets the variable `is_deleted_branch_no_usable_repository` to a
## nonempty value (true) if this returns status 2 because DIRECTORY is a
## directory at which git can use no repository, and to the empty string
## (false) otherwise, including when DIRECTORY does not exist or is not a
## directory.  Git can use no repository at DIRECTORY if no repository
## contains DIRECTORY; if the one that contains it is broken, such as a linked
## worktree whose `.git` file names a git directory that no longer exists; if
## git refuses it, such as one that another user owns and that
## `safe.directory` does not allow; or if git cannot enter DIRECTORY.  The
## variable lets a caller explain status 2 without asking git again.
##
## Also sets the variable `is_deleted_branch_heads`, when this returns status
## 1, to lines "SHA<TAB>refname" that the remote listed, such as
## "3f2a9c...<TAB>refs/heads/feature", among which is one for each upstream
## ref of the branch that exists in the remote; and sets it to the empty
## string otherwise.  The variable lets a caller learn the commit that the
## remote branch names without asking the remote again.
##
## Also sets the variable `is_deleted_branch_unpushed` to a nonempty value
## (true) if this returns status 3 because the branch has no upstream
## configuration of its own and the clone shows no sign that it was pushed,
## and to the empty string (false) otherwise.  The variable lets a caller ask
## some other source, such as GitHub, about such a branch.
##
## The body lives here rather than in the command so that the other commands
## of this package can ask the question directly.
is_deleted_branch() {
  is_deleted_branch_dir="$1"
  is_deleted_branch_no_usable_repository=
  is_deleted_branch_heads=
  is_deleted_branch_unpushed=

  # A path that does not exist -- or that exists but is not a directory -- is
  # certainly not a working tree.  Reject it here rather than leaving it to
  # `git -C`, for which the empty string is a documented no-op:
  # `git -C '' rev-parse` would answer about the current directory rather than
  # about the argument.
  # The `physical_path` call below also rejects the empty string, but only as
  # a side effect of `cd -- ''` failing; this test states the requirement
  # directly.
  if [ ! -d "${is_deleted_branch_dir}" ]; then
    return 2
  fi

  # A directory that holds nothing but leftovers, such as Eclipse `.project`
  # files and a Python `.venv` directory, is the leftover of a branch directory
  # whose working tree is gone:  what remains is what other tools made, and
  # none of the branch itself.  Such a directory is as removable as one whose
  # branch was deleted in its remote, so answer 0 for it.  `only_leftovers`
  # says which files and directories are leftovers.  The tests below would
  # call such a directory "not the top level of a working tree" (status 2):
  # that is true, and it would leave the caller's question -- may this
  # directory be removed? -- unanswered when it has an answer.
  #
  # Answer 0 only for a directory of leftovers that no working tree claims:
  # one at which git can use no repository, or one in a working tree that
  # tracks none of its files, such as a leftover in a home directory that is a
  # repository of configuration files.  A directory in a working tree that
  # tracks a file in it, such as a test fixture that holds a `*.egg-info`
  # directory, is part of that working tree, and removing it would delete
  # tracked files.  The top level of a working tree holds its `.git`, which is
  # not a leftover.

  # `git -C DIR rev-parse` succeeds for every directory within a working tree,
  # so also require that DIRECTORY is that working tree's top level.  A
  # subdirectory is not itself a working tree, and answering for the enclosing
  # one would answer a question that the caller did not ask.
  #
  # `--is-bare-repository` prints a line, "true" or "false", whenever git can
  # use a repository at DIRECTORY, even one that has no working tree, such as a
  # bare repository or a `.git` directory.  For such a repository,
  # `--show-toplevel` then fails in recent versions of git and prints an empty
  # line in older ones.  So a failure with no output means that git can use no
  # repository there.
  if ! is_deleted_branch_toplevel="$(git -C "${is_deleted_branch_dir}" rev-parse \
    --is-bare-repository --show-toplevel 2> /dev/null)"; then
    if [ -z "${is_deleted_branch_toplevel}" ]; then
      if is_leftover_tree "${is_deleted_branch_dir}"; then
        return 0
      fi
      # shellcheck disable=SC2034 # Callers read it; see the documentation above.
      is_deleted_branch_no_usable_repository=1
    fi
    return 2
  fi
  # Remove the line that `--is-bare-repository` printed.  A command
  # substitution removes trailing newlines, so an empty last line leaves none.
  case "${is_deleted_branch_toplevel}" in
    *'
'*)
      is_deleted_branch_toplevel="${is_deleted_branch_toplevel#*
}"
      ;;
    *) is_deleted_branch_toplevel= ;;
  esac
  if [ -z "${is_deleted_branch_toplevel}" ]; then
    # A bare repository has no working tree, so it is not on any branch.
    return 2
  fi
  # A pathname that cannot be canonicalized means that whether DIRECTORY is
  # the top level of a working tree cannot be determined.
  # (status 2 would assert that DIRECTORY is not the top level of a working
  # tree.)
  if ! is_deleted_branch_dir_real="$(physical_path "${is_deleted_branch_dir}")"; then
    echo "${SCRIPT_NAME}: cannot canonicalize: ${is_deleted_branch_dir}" >&2
    return 3
  fi
  if ! is_deleted_branch_top_real="$(physical_path "${is_deleted_branch_toplevel}")"; then
    echo "${SCRIPT_NAME}: cannot canonicalize: ${is_deleted_branch_toplevel}" >&2
    return 3
  fi
  if [ "${is_deleted_branch_dir_real}" != "${is_deleted_branch_top_real}" ]; then
    # Not the top level of a working tree, so it is not on any branch, deleted
    # or otherwise.  It is a leftover if the working tree tracks no file in it,
    # which is status 1 of `git ls-files --error-unmatch`.
    if is_leftover_tree "${is_deleted_branch_dir}"; then
      git -C "${is_deleted_branch_dir}" ls-files --error-unmatch -- . \
        > /dev/null 2>&1
      if [ "$?" -eq 1 ]; then
        return 0
      fi
    fi
    return 2
  fi

  # A detached HEAD is not on a branch, so there is no remote branch to ask
  # about, and whether a branch was deleted cannot be determined.
  # Strip the known prefix ourselves, because `symbolic-ref --short` can return
  # "heads/BRANCH" when a tag and the branch have the same name.
  if ! is_deleted_branch_ref="$(git -C "${is_deleted_branch_dir}" symbolic-ref \
    --quiet HEAD 2> /dev/null)"; then
    return 3
  fi
  is_deleted_branch_branch="${is_deleted_branch_ref#refs/heads/}"

  # A branch with no commit does not yet exist even locally, so it was never
  # pushed and it was not deleted.  `git clone` of an empty repository leaves
  # HEAD on such a branch, and gives it upstream configuration that no push
  # ever justified.
  # `rev-parse --verify --quiet` exits 1 when the ref does not exist, which is
  # the case this tests for but would abort a caller that runs under `set -e`.
  is_deleted_branch_commit="$(git -C "${is_deleted_branch_dir}" rev-parse \
    --verify --quiet "${is_deleted_branch_ref}" || true)"
  if [ -z "${is_deleted_branch_commit}" ]; then
    return 3
  fi

  # The branch's upstream configuration:  a remote name and one or more refs
  # such as "refs/heads/BRANCH".
  # `git config --get` exits 1 when the key is not set, which a branch that has
  # no upstream configuration -- the common case that the comment below
  # describes -- is expected to be, but would abort a caller that runs under
  # `set -e`.
  is_deleted_branch_branch_remote="$(git -C "${is_deleted_branch_dir}" config \
    --get "branch.${is_deleted_branch_branch}.remote" || true)"
  is_deleted_branch_merge_refs="$(git -C "${is_deleted_branch_dir}" config \
    --get-all "branch.${is_deleted_branch_branch}.merge" || true)"

  # A branch exists in a remote because someone pushed it there, so ask the
  # remote that `git push` uses.  `push_remote` determines it; answering
  # "cannot tell" for a branch that was never pushed to the remote that
  # `remote.pushDefault` names is one reason for the order that it documents.
  is_deleted_branch_remote="$(push_remote "${is_deleted_branch_dir}" \
    "${is_deleted_branch_branch}")"
  if [ -z "${is_deleted_branch_remote}" ]; then
    # The clone has no remote, or it has several and none is named "origin",
    # so there is no remote branch to ask about.
    return 3
  fi

  # A branch has no upstream configuration until some command sets it, and
  # neither `git checkout -b BRANCH` (which `git-new-branch` runs) nor
  # `git push REMOTE BRANCH` sets it.  Such a branch can still exist in a
  # remote, under the name that `git push` gives it:  a branch of the same
  # name.  `branch.BRANCH.merge` names refs in `branch.BRANCH.remote`, so it
  # describes no other remote, and Git ignores it when `branch.BRANCH.remote`
  # is unset (`git pull` then reports "no tracking information").
  #
  # Nor does `branch.BRANCH.merge` always name the branch's own ref:  after
  # `git checkout -b BRANCH REMOTE/OTHER`, it names OTHER, which is someone
  # else's branch.  The branch itself was never pushed, so OTHER's deletion
  # does not make it deleted.  `is_deleted_branch_own_refs` keeps only the
  # refs that are the branch's own, and a branch with none is judged as if it
  # had no upstream configuration.
  is_deleted_branch_configured=0
  is_deleted_branch_upstream_refs="refs/heads/${is_deleted_branch_branch}"
  if [ -n "${is_deleted_branch_merge_refs}" ] \
    && [ "${is_deleted_branch_remote}" = "${is_deleted_branch_branch_remote}" ]; then
    is_deleted_branch_own="$(is_deleted_branch_own_refs \
      "${is_deleted_branch_dir}" "${is_deleted_branch_remote}" \
      "${is_deleted_branch_branch}" "${is_deleted_branch_merge_refs}")"
    if [ -n "${is_deleted_branch_own}" ]; then
      is_deleted_branch_configured=1
      is_deleted_branch_upstream_refs="${is_deleted_branch_own}"
    fi
  fi

  if [ "${is_deleted_branch_configured}" -eq 0 ] \
    && ! is_deleted_branch_was_pushed "${is_deleted_branch_dir}" \
      "${is_deleted_branch_remote}" "${is_deleted_branch_branch}" \
      "${is_deleted_branch_ref}" "${is_deleted_branch_commit}"; then
    # The branch has no upstream configuration of its own and no sign of
    # having been pushed, so it was probably never pushed, and a branch that
    # was never pushed was not deleted.  Contacting the remote could not
    # settle the question:  a branch of this name in the remote might be
    # someone else's, and the absence of one is what a never-pushed branch and
    # a deleted branch both look like.  Answering without the network also
    # keeps a scan of many never-pushed branches, such as
    # `git-orphaned-branches` performs, from making one network request per
    # branch.
    # shellcheck disable=SC2034 # Callers read it; see the documentation above.
    is_deleted_branch_unpushed=1
    return 3
  fi

  # A ref name cannot contain a newline.  Preserve each configured merge value
  # as one argument so that the branch counts as existing if any configured
  # upstream ref exists.
  is_deleted_branch_saved_ifs="${IFS}"
  IFS='
'
  set -f
  # shellcheck disable=SC2086
  set -- ${is_deleted_branch_upstream_refs}
  set +f
  IFS="${is_deleted_branch_saved_ifs}"

  # Ask each repository that `git push` to the remote updates, and the one
  # that it fetches from, which differ if `remote.<name>.pushurl` names
  # another; see `branch_targets`.  The branch still exists if any of them has
  # it.  A pathname or a URL cannot contain a newline.
  is_deleted_branch_targets="$(branch_targets "${is_deleted_branch_dir}" \
    "${is_deleted_branch_remote}")"
  # The number of repositories that could not be asked; the variables
  # `is_deleted_branch_failed_target_N` and `is_deleted_branch_failed_error_N`
  # hold the Nth of them and why.  They are warned about only if no other
  # repository has the branch, because a warning about a question that
  # another repository answered would report an error where there is none.
  is_deleted_branch_failures=0
  IFS='
'
  set -f
  for is_deleted_branch_target in ${is_deleted_branch_targets}; do
    IFS="${is_deleted_branch_saved_ifs}"
    set +f
    if remote_has_ref "${is_deleted_branch_dir}" "${is_deleted_branch_target}" "$@"; then
      # The branch still exists in the remote.
      # shellcheck disable=SC2034 # Callers read it; see the documentation above.
      is_deleted_branch_heads="${remote_has_ref_heads}"
      return 1
    else
      is_deleted_branch_query_status="$?"
    fi
    if [ "${is_deleted_branch_query_status}" -eq 2 ]; then
      # The remote could not be contacted (say, the network is down), so it is
      # unknown whether the branch still exists there.
      is_deleted_branch_failures=$((is_deleted_branch_failures + 1))
      is_deleted_branch_failed_error="${remote_has_ref_error}"
      eval "is_deleted_branch_failed_target_${is_deleted_branch_failures}=\${is_deleted_branch_target}"
      eval "is_deleted_branch_failed_error_${is_deleted_branch_failures}=\${is_deleted_branch_failed_error}"
    fi
  done
  IFS="${is_deleted_branch_saved_ifs}"
  set +f
  if [ "${is_deleted_branch_failures}" -gt 0 ]; then
    is_deleted_branch_failed_target=''
    is_deleted_branch_index=1
    while [ "${is_deleted_branch_index}" -le "${is_deleted_branch_failures}" ]; do
      eval "is_deleted_branch_failed_target=\${is_deleted_branch_failed_target_${is_deleted_branch_index}}"
      eval "is_deleted_branch_failed_error=\${is_deleted_branch_failed_error_${is_deleted_branch_index}}"
      warn_cannot_list_branches "${is_deleted_branch_failed_target}" \
        "${is_deleted_branch_dir}" "${is_deleted_branch_failed_error}"
      is_deleted_branch_index=$((is_deleted_branch_index + 1))
    done
    return 3
  fi
  # The branch was deleted in the remote.
  return 0
}
