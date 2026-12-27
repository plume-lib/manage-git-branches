# Usage: git diff -U1 --no-ext-diff --no-color --no-prefix OLD NEW \
#          | awk -f find-split-comments.awk
#
# Finds each place where a formatter split a line of a comment's paragraph
# without refilling the paragraph, as google-java-format does to a "//"
# comment line that is too long, and so left a short line in the middle of the
# paragraph, such as the second of these lines:
#
#   // A constructor call retains what is known about the field, unless
#   // the
#   // constructor might invalidate it.
#
# OLD and NEW are the versions before and after the formatting.  Prints a line
# "FILE:LINE" for each such short line, where LINE is its line number in NEW.
# FILE is as `git diff` writes it, so git quotes an unusual pathname.
#
# Only a line that consists of a "//" comment counts.  A split is reported only
# if the next line continues the paragraph, that is, if it is a "//" comment
# that has text:  splitting the last line of a paragraph does no harm.

# Returns LINE without its indentation, or "" if LINE is not a "//" comment
# that has text.
function comment(line) {
  sub(/^[ \t]+/, "", line)
  sub(/[ \t\r]+$/, "", line)
  return line ~ /^\/\/+[ \t]*[^ \t\/]/ ? line : ""
}

# Returns the text of COMMENT, a result of `comment`, without its "//".
function text(comment) {
  sub(/^\/\/+[ \t]*/, "", comment)
  return comment
}

# Examines the change that replaced removed[1..removed_count] by
# added[1..added_count], whose first added line is line `added_start` of NEW,
# and forgets the change.  NEXT_LINE is the line of NEW that follows the
# change, or "" if it is unknown.
function end_change(next_line,    i, j, first, joined, wanted) {
  added[added_count + 1] = next_line
  j = 1
  for (i = 1; i <= removed_count && j <= added_count; i++) {
    first = j
    wanted = comment(removed[i])
    joined = comment(added[j])
    if (wanted == "" || joined == "") {
      # The rest of the change is compared only as far as its lines correspond.
      if (removed[i] != added[j]) break
      j++
      continue
    }
    j++
    while (length(joined) < length(wanted) && j <= added_count \
      && comment(added[j]) != "") {
      joined = joined " " text(comment(added[j]))
      j++
    }
    if (joined != wanted) break
    if (j - first > 1 && comment(added[j]) != "") {
      print file ":" (added_start + j - 2)
    }
  }
  removed_count = 0
  added_count = 0
}

# A hunk's body has as many lines of OLD and of NEW as its header says, so that
# a removed line "-- x", which the diff shows as "--- x", is not a file header.
old_left > 0 || new_left > 0 {
  kind = substr($0, 1, 1)
  line = substr($0, 2)
  if (kind == "-") {
    removed[++removed_count] = line
    old_left--
  } else if (kind == "+") {
    if (added_count == 0) added_start = new_line
    added[++added_count] = line
    new_line++
    new_left--
  } else if (kind == " ") {
    end_change(line)
    new_line++
    old_left--
    new_left--
  }
  if (old_left <= 0 && new_left <= 0) end_change("")
  next
}

/^\+\+\+ / {
  file = substr($0, 5)
  # Git writes a tab after a pathname that contains a space.
  sub(/\t$/, "", file)
}

# A hunk's header is "@@ -START[,COUNT] +START[,COUNT] @@", where COUNT is 1 if
# it is omitted.
/^@@ / {
  old_fields = split($2, old_range, ",")
  new_fields = split($3, new_range, ",")
  old_left = old_fields > 1 ? old_range[2] + 0 : 1
  new_left = new_fields > 1 ? new_range[2] + 0 : 1
  new_line = substr(new_range[1], 2) + 0
}
