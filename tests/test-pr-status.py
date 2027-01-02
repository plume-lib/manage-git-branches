"""Tests for the pr-status script that do not access GitHub or local repositories."""

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from typing import Any, ClassVar, NamedTuple
from unittest import mock

TOPLEVEL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOPLEVEL))

import pr_status  # ruff: ignore[module-import-not-at-top-of-file]
import pr_status_config  # ruff: ignore[module-import-not-at-top-of-file]

REPO = types.SimpleNamespace(gh="owner/repo", keywords=[])

# The page of a failed GitHub Actions job.
JOB_URL = "https://github.com/owner/repo/actions/runs/7/job/8"
# The page of a failed commit status, as CircleCI posts one.
STATUS_URL = "https://app.circleci.com/pipelines/gh/owner/repo/7"

# The pages of an Azure Pipelines build and of one of its jobs.
AZURE_BUILD_URL = "https://dev.azure.com/org/4dcb7892/_build/results?buildId=20808"
AZURE_JOB_URL = AZURE_BUILD_URL + "&view=logs&jobId=07b675cd-c556-55f2-87f8-eb4969b48193"


class TableRowTest(unittest.TestCase):
    """Tests for table_row."""

    def test_escapes_pipes_within_cells(self):
        """A pipe within a cell does not create another Markdown table column."""
        self.assertEqual(
            pr_status.table_row(["Unbox && and ||", "second"]),
            r"| Unbox && and \|\| | second |",
        )
        self.assertEqual(pr_status.table_row([r"already \| escaped"]), r"| already \| escaped |")

    def test_pads_each_cell_with_one_space(self):
        """Each cell has exactly one space on each side, and an empty cell is "| |"."""
        self.assertEqual(
            pr_status.table_row([" leading", "trailing  ", "", " ", " both "]),
            "| leading | trailing | | | both |",
        )


class UpdatedPrDescriptionTest(unittest.TestCase):
    """Tests for updated_pr_description."""

    def test_adds_sorted_lines_before_body(self):
        """New landing-order lines precede the existing description."""
        self.assertEqual(
            pr_status.updated_pr_description("Description.", REPO, {30, 10}, {40, 20}),
            "Land after #10.\nLand after #30.\nLand before #20.\nLand before #40.\n\nDescription.",
        )

    def test_moves_final_block_to_beginning(self):
        """A landing-order block that ends the description moves to its beginning."""
        body = "Description.\n\nMore.\n\nLand after #10.\n\nLand before #30.\n\n"
        self.assertEqual(
            pr_status.updated_pr_description(body, REPO, {10}, {30}),
            "Land after #10.\nLand before #30.\n\nDescription.\n\nMore.\n",
        )

    def test_retains_block_within_body(self):
        """A landing-order block that is followed by other text stays where it is."""
        body = "Description.\n\nLand after #10.\n\nDetails.\n"
        self.assertEqual(pr_status.updated_pr_description(body, REPO, {10}, set()), body)

    def test_replaces_lines_and_retains_land_with(self):
        """All 3 groups use the conventional order."""
        body = "Description.\n\nLand before #90.\nLand with #50.\nLand after #80.\n\nDetails.\n"
        self.assertEqual(
            pr_status.updated_pr_description(body, REPO, {20, 10}, {40, 30}),
            "Description.\n\nLand after #10.\nLand after #20.\nLand with #50.\n"
            "Land before #30.\nLand before #40.\n\nDetails.\n",
        )

    def test_land_with_takes_precedence(self):
        """A land-with relationship is not also written as a before/after relationship."""
        body = "Land with #20."
        self.assertEqual(
            pr_status.updated_pr_description(body, REPO, {10, 20}, {20, 30}),
            "Land after #10.\nLand with #20.\nLand before #30.",
        )

    def test_removes_obsolete_block_and_separator(self):
        """Removing a final landing-order block does not leave a blank line."""
        self.assertEqual(
            pr_status.updated_pr_description(
                "Description.\n\nLand after #10.\n", REPO, set(), set()
            ),
            "Description.\n",
        )

    def test_preserves_unconventional_prose(self):
        """Only complete conventional lines are managed."""
        body = "Please land after #10 because the API changes."
        self.assertEqual(pr_status.updated_pr_description(body, REPO, set(), set()), body)

    def test_retains_text_of_lenient_lines(self):
        """A lenient landing-order line that is still correct is retained verbatim."""
        body = (
            "Description.\n\nLand before #30\n"
            "Land after https://github.com/owner/repo/pull/10.  Until #10 lands, it is here.\n"
            "Land after #20, which is obsolete.\n\nDetails.\n"
        )
        self.assertEqual(
            pr_status.updated_pr_description(body, REPO, {10}, {30}),
            "Description.\n\n"
            "Land after https://github.com/owner/repo/pull/10.  Until #10 lands, it is here.\n"
            "Land before #30\n\nDetails.\n",
        )

    def test_idempotent(self):
        """An up-to-date description is unchanged."""
        body = "Land after #10.\nLand with #20.\nLand before #30.\n\nDescription."
        self.assertEqual(pr_status.updated_pr_description(body, REPO, {10}, {30}), body)

    def test_land_with_takes_precedence_in_both_descriptions(self):
        """Land-with suppresses a generated line in the other PR's description."""
        repo = types.SimpleNamespace(
            gh="owner/repo", prs={1: {"body": "Land with #2."}, 2: {"body": ""}}
        )
        model = types.SimpleNamespace(
            repo=repo,
            open={1, 2},
            excluded=set(),
            direct={1: {2}, 2: set()},
            dependents={1: set(), 2: {1}},
            unit={1: {1, 2}, 2: {1, 2}},
            external={1: [], 2: []},
            unknown_external={1: [], 2: []},
            cycle_affected=set(),
        )
        self.assertEqual(pr_status.description_updates([model]), [])

    def test_replaces_external_prerequisites(self):
        """A PR in another repository that is no longer a prerequisite is removed."""
        body = "Land after other/repo#1592.\nLand after other/repo#1625.\n\nDescription.\n"
        self.assertEqual(
            pr_status.updated_pr_description(body, REPO, set(), set(), ["other/repo#1625"]),
            "Land after other/repo#1625.\n\nDescription.\n",
        )

    def test_adds_sorted_external_prerequisites(self):
        """External prerequisites follow the prerequisites in the PR's own repository."""
        self.assertEqual(
            pr_status.updated_pr_description(
                "Description.", REPO, {10}, set(), ["other/repo#1000", "other/repo#999", "a/b#5"]
            ),
            "Land after #10.\nLand after a/b#5.\n"
            "Land after other/repo#999.\nLand after other/repo#1000.\n\nDescription.",
        )

    def test_retains_external_land_with_and_land_before(self):
        """External land-with and land-before lines are retained."""
        body = "Land before other/repo#3.\nLand with other/repo#2.\nLand after other/repo#1."
        self.assertEqual(
            pr_status.updated_pr_description(body, REPO, set(), set(), ["other/repo#2"]),
            "Land with other/repo#2.\nLand before other/repo#3.",
        )


class MalformedLandingLinesTest(unittest.TestCase):
    """Tests for malformed_landing_lines."""

    def test_finds_malformed_lines(self):
        """Only lines that start like a landing-order line but are not one are found."""
        body = (
            "Land after #10.\nLand after #10 and #20.\nLand with #30\nLand before PR 40.\n"
            "Land after\nLand with#50.\nLand before\t#60.\n"
            "Land before other/repo#5.\nPlease land after #10.\nLanding after #10.\n"
            "Land without #70.\nLand afterwards.\n"
        )
        self.assertEqual(
            pr_status.malformed_landing_lines(body, REPO),
            [
                "Land after #10 and #20.",
                "Land before PR 40.",
                "Land after",
                "Land with#50.",
                "Land before\t#60.",
            ],
        )

    def test_accepts_lenient_lines(self):
        """A line may omit its period, and its other text may name only the same PR."""
        body = (
            "Land after #10, which changes the API.\n"
            "Land after https://github.com/owner/repo/pull/20.  Until #20 lands, the diff"
            " includes #20's changes.\n"
            "Land with https://github.com/other/repo/pull/30\n"
            "Land before owner/repo#40\n"
            "Land after #50, which needs #60.\n"
            "Land after #70.  See https://github.com/other/repo/pull/70.\n"
        )
        self.assertEqual(
            pr_status.malformed_landing_lines(body, REPO),
            [
                "Land after #50, which needs #60.",
                "Land after #70.  See https://github.com/other/repo/pull/70.",
            ],
        )


class LandingLineTest(unittest.TestCase):
    """Tests for landing_line."""

    def test_normalizes_ref(self):
        """A PR in the same repository is "#N", and others are "owner/repo#N"."""
        self.assertEqual(pr_status.landing_line("Land after #10.", REPO.gh), ("after", "#10"))
        self.assertEqual(
            pr_status.landing_line("Land before https://github.com/owner/repo/pull/20", REPO.gh),
            ("before", "#20"),
        )
        self.assertEqual(
            pr_status.landing_line("Land with https://github.com/other/repo/pull/30", REPO.gh),
            ("with", "other/repo#30"),
        )


class LandAfterNumbersTest(unittest.TestCase):
    """Tests for land_after_numbers and pr-status --print-land-after."""

    BODY = (
        "Land after #9.\r\n"
        "Land after Owner/Repo#09 (it adds the helper).\n"
        "Land after https://github.com/owner/repo/pull/11\n"
        "Land after #12 and #13.\n"
        "Land after other/repo#14.\n"
        "Land before #15.\n"
        "Text that says Land after #16.\n"
    )

    def test_numbers(self):
        """Only "Land after" lines that name one PR of the repository, in any case, count."""
        self.assertEqual(pr_status.land_after_numbers(self.BODY, "owner/repo"), [9, 9, 11])

    def test_print_land_after(self):
        """pr-status --print-land-after prints the numbers, one per line."""
        result = subprocess.run(
            [
                sys.executable,
                PrintConflictingPushChainsTest.PR_STATUS,
                "--print-land-after",
                "owner/repo",
            ],
            input=self.BODY,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "9\n9\n11\n")


class StatedPrerequisitesTest(unittest.TestCase):
    """Tests for stated_relations."""

    repo = types.SimpleNamespace(gh="owner/repo", keywords=[])

    def test_land_with_is_partner(self):
        """A land-with PR is a partner, not a prerequisite."""
        self.assertEqual(
            pr_status.stated_relations("Land with #5.", self.repo),
            (set(), set(), set(), {5}, set()),
        )

    def test_after_with_before(self):
        """One sentence can name a prerequisite, a partner, and a dependent."""
        self.assertEqual(
            pr_status.stated_relations("Land it after #1, with #2, and before #3.", self.repo),
            ({1}, set(), {3}, {2}, set()),
        )

    def test_this_pr_as_object(self):
        """In "land after it", the named PRs land after this PR."""
        self.assertEqual(
            pr_status.stated_relations("To land after it: #1 and #2.", self.repo),
            (set(), set(), {1, 2}, set(), set()),
        )
        self.assertEqual(
            pr_status.stated_relations("To land before this PR: #3.", self.repo),
            ({3}, set(), set(), set(), set()),
        )

    def test_land_with_other_repository(self):
        """A land-with PR in another repository is an external partner."""
        self.assertEqual(
            pr_status.stated_relations("Land with other/repo#5.", self.repo),
            (set(), set(), set(), set(), {"other/repo#5"}),
        )

    def test_negation(self):
        """A negated keyword names no relationship."""
        none = (set(), set(), set(), set(), set())
        for body in [
            "This PR does not depend on any of them:\n* #5 and #6:  refactorings.",
            "It doesn't depend on #5.",
            "It doesn\u2019t really depend on #5.",
            "It no longer builds on #5.",
            "Do not land after #5.",
        ]:
            with self.subTest(body=body):
                self.assertEqual(pr_status.stated_relations(body, self.repo), none)
        self.assertEqual(
            pr_status.stated_relations("It is not new, but it depends on #5.", self.repo),
            ({5}, set(), set(), set(), set()),
        )

    def test_landing_line_is_a_sentence(self):
        """A landing-order line without a final period is a sentence by itself."""
        for body, relations in [
            ("Land after #5\nFixes #7.", ({5}, set(), set(), set(), set())),
            ("Land with #5\nFixes #7", (set(), set(), set(), {5}, set())),
            ("Land after #5 and #6\nFixes #7.", ({5, 6}, set(), set(), set(), set())),
            ("Do not merge\nLand after #5.\n\nBody.", ({5}, set(), set(), set(), set())),
            ("Land before #5\r\nFixes #7\r\n", (set(), set(), {5}, set(), set())),
        ]:
            with self.subTest(body=body):
                self.assertEqual(pr_status.stated_relations(body, self.repo), relations)


class ModelTest(unittest.TestCase):
    """Tests for Model."""

    @staticmethod
    def raw_model(bodies, contains, gh="owner/repo", bases=None, config=None):
        """Build a model, without its graph, of open PRs.

        The PRs have the given descriptions and branch containment.  bases maps a PR's
        number to the number of the PR whose branch is its base branch; every other PR's
        base branch is the default branch.  config is the repository's entry in the config,
        such as {"excluded": {"prs": [7]}}.

        Returns:
            The model.
        """
        bases = bases or {}
        prs = {
            n: {
                "body": body,
                "baseRefName": f"b{bases[n]}" if n in bases else "master",
                "owner": "owner",
                "headRefName": f"b{n}",
            }
            for n, body in bodies.items()
        }
        repo = types.SimpleNamespace(
            name=gh,
            gh=gh,
            prefix=f"{gh.split('/')[1]}#",
            owner=gh.split("/")[0],
            default_branch="master",
            keywords=[],
            prs=prs,
            contains=contains,
            closed_state={},
            state_of=lambda _: None,
            url=lambda n: f"https://github.com/{gh}/pull/{n}",
        )
        return pr_status.Model(repo, {"repos": {gh: config or {}}})

    def model(self, bodies, contains, bases=None, config=None):
        """Build a model of open PRs with the given descriptions and branch containment.

        bases and config are as for raw_model.

        Returns:
            The model.
        """
        model = self.raw_model(bodies, contains, bases=bases, config=config)
        pr_status.unite_partners([model])
        return model

    @staticmethod
    def updated_bodies(model):
        """Return the descriptions that description_updates would write.

        Returns:
            A map from each PR's number to its description after the update.
        """
        bodies = {n: model.repo.prs[n]["body"] for n in model.open}
        for update in pr_status.description_updates([model]):
            bodies[update.number] = update.body
        return bodies

    def test_stacked_pr_lands_after_base_pr(self):
        """A PR whose base branch is another PR's branch lands after it, by default."""
        model = self.model({1: "", 2: ""}, {(2, 1)}, bases={2: 1})
        self.assertEqual(model.cyclic, [])
        self.assertEqual(model.blocked(), [2])
        self.assertEqual(self.updated_bodies(model), {1: "Land before #2.", 2: "Land after #1."})

    def test_landing_line_without_period(self):
        """The line after a landing-order line, or before it, does not change its meaning.

        PR 1's "Do not merge" does not negate its "Land after #5", and its "Fixes #7" names
        no prerequisite.  So PR 1's description keeps its line, and PR 7's gains none.
        """
        bodies = {1: "Do not merge\nLand after #5\nFixes #7.", 5: "", 7: ""}
        with mock.patch.object(pr_status, "query_pr_states", return_value={}):
            model = self.model(bodies, set())
        self.assertEqual(model.direct[1], {5})
        self.assertEqual(self.updated_bodies(model), bodies | {5: "Land before #1."})

    def test_fix_lands_before_base_pr(self):
        """A stacked PR that says to land before its base PR is a fix to that PR."""
        for bodies in (
            {1: "", 2: "Land before #1.\n\nFix it."},
            {1: "Land after #2.", 2: "Fix it."},
        ):
            with self.subTest(bodies=bodies):
                model = self.model(bodies, {(2, 1)}, bases={2: 1})
                self.assertEqual(model.cyclic, [])
                self.assertEqual(model.lands_into, {2: 1})
                self.assertEqual(model.direct, {1: {2}, 2: set()})
                self.assertEqual((model.dependents[1], model.dependents[2]), (set(), {1}))
                # The fix's branch is still updated from its base PR's branch.
                self.assertEqual(model.update_direct, {1: set(), 2: {1}})
                self.assertEqual(model.blocked(), [1])
                self.assertEqual(model.deepest_roots(), {2})
                self.assertEqual(
                    self.updated_bodies(model),
                    {1: "Land after #2.", 2: "Land before #1.\n\nFix it."},
                )

    def test_contradictory_stacked_pr_is_cycle(self):
        """Descriptions that disagree about a stacked PR's landing order form a cycle."""
        for bodies in (
            {1: "Land before #2.", 2: "Land before #1."},
            {1: "Land after #2.", 2: "Land after #1."},
        ):
            with self.subTest(bodies=bodies):
                model = self.model(bodies, {(2, 1)}, bases={2: 1})
                self.assertEqual(model.lands_into, {})
                self.assertEqual(model.cyclic, [1, 2])

    def test_pr_on_fix_lands_after_base_pr(self):
        """A PR that builds on a fix lands after the fix's base PR, too."""
        model = self.model(
            {1: "", 2: "Land before #1.", 3: ""}, {(2, 1), (3, 1), (3, 2)}, bases={2: 1, 3: 2}
        )
        self.assertEqual(model.cyclic, [])
        self.assertEqual(model.direct, {1: {2}, 2: set(), 3: {1}})
        self.assertEqual(model.update_direct, {1: set(), 2: {1}, 3: {2}})
        self.assertEqual(model.blocked(), [1, 3])
        self.assertEqual(
            self.updated_bodies(model),
            {1: "Land after #2.\nLand before #3.", 2: "Land before #1.", 3: "Land after #1."},
        )

    def test_fix_to_fix_lands_first(self):
        """A fix to a fix lands into the fix's branch, before the fix lands."""
        model = self.model(
            {1: "", 2: "Land before #1.", 3: "Land before #2."},
            {(2, 1), (3, 1), (3, 2)},
            bases={2: 1, 3: 2},
        )
        self.assertEqual(model.cyclic, [])
        self.assertEqual(model.direct, {1: {2}, 2: {3}, 3: set()})
        self.assertEqual(model.update_direct, {1: set(), 2: {1}, 3: {2}})
        self.assertEqual(model.blocked(), [1, 2])

    def test_fix_that_lands_after_another_fix_stays_a_fix(self):
        """Updating the descriptions keeps the statement that makes each fix a fix.

        Fixes 2 and 3 both land into 1's branch, and 3 lands after 2.  Then 1 depends on 2
        only transitively, through 3, but 2's description must still say to land before 1.
        """
        model = self.model(
            {1: "", 2: "Land before #1.", 3: "Land before #1.\nLand after #2."},
            {(2, 1), (3, 1), (3, 2)},
            bases={2: 1, 3: 1},
        )
        self.assertEqual(model.cyclic, [])
        self.assertEqual(model.lands_into, {2: 1, 3: 1})
        self.assertEqual(model.direct, {1: {2, 3}, 2: set(), 3: {2}})
        bodies = self.updated_bodies(model)
        self.assertEqual(
            bodies,
            {
                1: "Land after #2.\nLand after #3.",
                2: "Land before #1.\nLand before #3.",
                3: "Land after #2.\nLand before #1.",
            },
        )
        # The updated descriptions describe the same model.
        model = self.model(bodies, {(2, 1), (3, 1), (3, 2)}, bases={2: 1, 3: 1})
        self.assertEqual(model.cyclic, [])
        self.assertEqual(model.lands_into, {2: 1, 3: 1})
        self.assertEqual(self.updated_bodies(model), bodies)

    def test_keeps_landing_lines_that_name_an_excluded_pr(self):
        """A description keeps its landing-order lines that name a PR that the config excludes.

        PRs 7 and 8 are excluded but still open.  PR 5's lines that name them are kept, though
        the analysis ignores them, and description_updates warns about each such line.  PR 5's
        other lines are updated; in particular, PR 5 loses its line that names PR 10, which the
        config excludes but which is not open.  PR 7's description, which names PR 6, is not
        updated, and PR 6 gains no line that names PR 7.
        """
        bodies = {
            5: "Land after #7.\nLand after #9.\nLand after #10.\nLand before #8.\n\nBody.",
            6: "Land after #5.",
            7: "Land after #6.",
            8: "",
        }
        stderr = io.StringIO()
        with (
            mock.patch.object(pr_status, "query_pr_states", return_value={}),
            mock.patch("sys.stderr", stderr),
        ):
            model = self.model(bodies, set(), config={"excluded": {"prs": [7, 8, 10]}})
            self.assertEqual(model.cyclic, [])
            self.assertEqual(model.blocked(), [6])
            self.assertEqual(
                self.updated_bodies(model),
                {
                    5: "Land after #7.\nLand before #6.\nLand before #8.\n\nBody.",
                    6: "Land after #5.",
                },
            )
        warnings = stderr.getvalue().splitlines()
        self.assertEqual(len(warnings), 2)
        self.assertIn("owner/repo/pull/5: ", warnings[0])
        self.assertTrue(warnings[0].endswith("names an excluded PR: Land after #7."))
        self.assertTrue(warnings[1].endswith("names an excluded PR: Land before #8."))

    def test_cycle_keeps_landing_lines(self):
        """No description gains or loses a line about a PR in or after a cycle.

        PRs 1 and 2 are in a cycle, PR 3 depends on it, and PR 4 is a prerequisite of PR 1.
        Each keeps its lines, except for the lines that name PR 9 and other/repo#6, which
        are not open.  PR 1 keeps its line that names PR 7, which the config excludes, and
        does not gain a line that names other/repo#8, which the config adds.  PRs 5 and 6
        are unaffected by the cycle, and their descriptions are updated.
        """
        bodies = {
            1: "Land after #2.\nLand after #7.\nLand after #9.\n"
            "Land after other/repo#5.\nLand after other/repo#6.",
            2: "Land after #1.",
            3: "Land after #2.\n\nBody.",
            4: "Land before #1.",
            5: "Land after #9.",
            6: "Land after #5.",
            7: "",
        }
        config = {
            "excluded": {"prs": [7]},
            "extra_external_dependencies": {"1": ["other/repo#8"]},
        }
        states = {"other/repo#5": "open", "other/repo#6": "closed", "other/repo#8": "open"}
        stderr = io.StringIO()
        with (
            mock.patch.dict(pr_status.EXTERNAL_STATE, states),
            mock.patch.object(pr_status, "query_pr_states", return_value={}),
            mock.patch("sys.stderr", stderr),
        ):
            model = self.model(bodies, set(), config=config)
            self.assertEqual(model.cyclic, [1, 2])
            self.assertEqual(model.cycle_affected, {1, 2, 3})
            self.assertEqual(model.external[1], ["other/repo#5", "other/repo#8"])
            self.assertEqual(
                self.updated_bodies(model),
                {n: body for n, body in bodies.items() if n != 7}
                | {
                    1: "Land after #2.\nLand after #7.\nLand after other/repo#5.",
                    5: "Land before #6.",
                },
            )
        warnings = stderr.getvalue().splitlines()
        self.assertEqual(len(warnings), 1)
        self.assertTrue(warnings[0].endswith("names an excluded PR: Land after #7."))

    class ExternalModel(NamedTuple):
        """A model whose external prerequisite pr-status looked up, and the warnings.

        Attributes:
            model: a Model.
            stderr: what pr-status wrote on standard error while it built the model.
        """

        model: pr_status.Model
        stderr: str

    def external_model(self, gh_pr_view, config=None):
        """Return a model of PR 5, which says "Land after other/repo#9.", in a repository.

        Args:
            gh_pr_view: a function that stands for `run`, which pr-status calls to look up
                other/repo#9 with `gh pr view`.
            config: as for raw_model.

        Returns:
            The model, and what pr-status wrote on standard error.
        """
        with (
            mock.patch.dict(pr_status.EXTERNAL_STATE, clear=True),
            mock.patch.object(pr_status, "query_pr_states", return_value={}),
            mock.patch.object(pr_status, "run", gh_pr_view),
            mock.patch("sys.stderr", new_callable=io.StringIO) as err,
        ):
            model = self.model({5: "Land after other/repo#9.\n\nBody."}, set(), config=config)
        return self.ExternalModel(model, err.getvalue())

    @staticmethod
    def failing(stderr):
        """Return a stand-in for `run` that fails with standard error `stderr`.

        Returns:
            A function that raises a CommandError with exit status 1.
        """

        def failing_run(cmd):
            raise pr_status.CommandError(1, cmd, "", stderr)

        return failing_run

    def assert_unknown_kept(self, result, *, also=()):
        """Assert that PR 5 keeps its line that names other/repo#9, but is not blocked.

        Args:
            result: an ExternalModel.
            also: the other PRs in other repositories whose state is unknown, which the
                config makes prerequisites of PR 5.
        """
        model = result.model
        self.assertEqual(model.external[5], [])
        self.assertEqual(model.unknown_external[5], sorted(["other/repo#9", *also]))
        self.assertFalse(model.is_blocked(5))
        self.assertEqual(model.blocked(), [])
        self.assertIn("cannot read the state of other/repo#9", result.stderr)
        self.assertIn('keeps each "Land after" line that names it', result.stderr)

    def test_unreadable_external_prerequisite_is_kept(self):
        """A PR in another repository whose state GitHub cannot report blocks nothing.

        The description keeps its line that names the PR.
        """
        result = self.external_model(self.failing("HTTP 502: Bad Gateway\n"))
        self.assert_unknown_kept(result)
        self.assertEqual(
            self.updated_bodies(result.model), {5: "Land after other/repo#9.\n\nBody."}
        )
        self.assertIn("HTTP 502: Bad Gateway", result.stderr)

    def test_configured_unreadable_external_prerequisite_is_kept(self):
        """A configured PR whose state GitHub cannot report blocks nothing."""
        result = self.external_model(
            self.failing("HTTP 502: Bad Gateway\n"),
            config={"extra_external_dependencies": {"5": ["other/repo#8"]}},
        )
        self.assert_unknown_kept(result, also=["other/repo#8"])
        self.assertEqual(
            self.updated_bodies(result.model),
            {5: "Land after other/repo#8.\nLand after other/repo#9.\n\nBody."},
        )

    def test_misspelled_external_repository_blocks_nothing(self):
        """A "Land after" line that names a nonexistent repository blocks nothing."""
        result = self.external_model(
            self.failing(
                "GraphQL: Could not resolve to a Repository with the name 'other/repo'."
                " (repository)\n"
            )
        )
        self.assert_unknown_kept(result)
        self.assertIn("(is other/repo misspelled, or is it private?)", result.stderr)

    def test_external_lookup_without_stderr(self):
        """A failure with no standard error is described by its exit status."""
        result = self.external_model(self.failing(""))
        self.assert_unknown_kept(result)
        self.assertIn("failed (exit status 1)", result.stderr)
        self.assertNotIn("failed:", result.stderr)

    def test_external_lookup_with_unexpected_output(self):
        """`gh pr view` that succeeds but prints no state leaves the state unknown."""
        result = self.external_model(lambda _: "<html>Bad Gateway</html>\n")
        self.assert_unknown_kept(result)
        self.assertIn("printed no state: <html>Bad Gateway</html>", result.stderr)

    def test_external_issue_is_not_prerequisite(self):
        """A number in another repository that is not a PR is no prerequisite."""
        result = self.external_model(
            self.failing(
                "GraphQL: Could not resolve to a PullRequest with the number of 9."
                " (repository.pullRequest)\n"
            )
        )
        self.assertEqual(result.model.external[5], [])
        self.assertEqual(result.model.unknown_external[5], [])
        self.assertFalse(result.model.is_blocked(5))
        self.assertEqual(self.updated_bodies(result.model), {5: "Body."})
        self.assertEqual(result.stderr, "")

    def test_fix_to_cycle_member_keeps_its_line(self):
        """A fix keeps its line that names its base PR, which is in a cycle.

        Fix 3 lands into 1's branch, and 1 is in a cycle with 2.  Neither the fix's
        "Land before #1." nor PR 1's lines change, and PR 1 gains no "Land after #3.".
        """
        bodies = {1: "Land after #2.", 2: "Land after #1.", 3: "Land before #1."}
        model = self.model(bodies, set(), bases={3: 1})
        self.assertEqual(model.lands_into, {3: 1})
        self.assertEqual(model.cyclic, [1, 2])
        self.assertEqual(model.cycle_affected, {1, 2})
        self.assertEqual(self.updated_bodies(model), bodies)

    def test_cycle_through_fix(self):
        """A cycle of dependencies that includes a fix's landing order is a cycle."""
        model = self.model(
            {1: "Land after #2.", 2: "Land after #3.", 3: "Land after #1."}, set(), bases={2: 1}
        )
        self.assertEqual(model.lands_into, {2: 1})
        self.assertEqual(model.cyclic, [1, 2, 3])
        self.assertEqual(model.cycle_affected, {1, 2, 3})

    def test_partner_of_base_pr_waits_for_fix(self):
        """A land-with partner of a base PR also lands after the base PR's fix."""
        model = self.model(
            {1: "Land with #3.", 2: "Land before #1.", 3: ""}, {(2, 1)}, bases={2: 1}
        )
        self.assertEqual(model.cyclic, [])
        self.assertEqual(model.blocked(), [1, 3])
        self.assertEqual(model.direct, {1: {2}, 2: set(), 3: {2}})
        # The partner's branch is not updated from the fix's branch.
        self.assertEqual(model.update_direct, {1: set(), 2: {1}, 3: set()})

    def test_partner_of_fix_does_not_wait_for_base_pr(self):
        """A land-with partner of a fix does not wait for the fix's base PR."""
        model = self.model(
            {1: "", 2: "Land before #1.\nLand with #4.", 4: ""}, {(2, 1)}, bases={2: 1}
        )
        self.assertEqual(model.cyclic, [])
        self.assertEqual(model.blocked(), [1])
        self.assertEqual(model.direct, {1: {2}, 2: set(), 4: set()})
        self.assertEqual(model.update_direct, {1: set(), 2: {1}, 4: set()})

    def test_pr_on_fix_waits_for_base_pr_without_containment(self):
        """A PR whose branch is updated from a fix's branch lands after the fix's base PR.

        That holds even if its branch lacks some of the base PR's commits.
        """
        for bodies, bases, contains in (
            ({1: "", 2: "Land before #1.", 3: ""}, {2: 1, 3: 2}, {(2, 1), (3, 2)}),
            ({1: "", 2: "Land before #1.", 3: "Land after #2."}, {2: 1}, {(2, 1)}),
        ):
            with self.subTest(bodies=bodies):
                model = self.model(bodies, contains, bases=bases)
                self.assertEqual(model.cyclic, [])
                self.assertEqual(model.direct, {1: {2}, 2: set(), 3: {1}})
                self.assertEqual(model.update_direct, {1: set(), 2: {1}, 3: {2}})
                self.assertEqual(model.blocked(), [1, 3])

    def test_fix_does_not_wait_for_commits_its_base_pr_lacks(self):
        """The base PR, not its fix, waits for the commits that only the fix's branch has."""
        model = self.model(
            {1: "", 2: "Land before #1.", 5: ""}, {(1, 5), (2, 1), (2, 5)}, bases={1: 5, 2: 1}
        )
        model_lagging = self.model(
            {1: "", 2: "Land before #1.", 5: ""}, {(2, 1), (2, 5)}, bases={2: 1}
        )
        for m in (model, model_lagging):
            self.assertEqual(m.cyclic, [])
            self.assertEqual(m.direct, {1: {2, 5}, 2: set(), 5: set()})
            self.assertEqual(m.blocked(), [1])

    def test_configured_dependency_on_fix(self):
        """A configured dependency of a base PR on its stacked PR makes the stacked PR a fix."""
        model = self.raw_model({1: "", 2: ""}, {(2, 1)}, bases={2: 1})
        model = pr_status.Model(
            model.repo, {"repos": {"owner/repo": {"extra_dependencies": [[1, 2]]}}}
        )
        pr_status.unite_partners([model])
        self.assertEqual(model.lands_into, {2: 1})
        self.assertEqual(model.cyclic, [])
        self.assertEqual(model.direct, {1: {2}, 2: set()})
        # The base PR's branch is not updated from the fix's branch.
        self.assertEqual(model.update_direct, {1: set(), 2: {1}})

    def test_push_commands_keep_base_pr_of_fix_in_cycle(self):
        """A base PR whose fix is in a cycle is still updated, unlike the cycle's members."""
        model = self.model(
            {1: "", 2: "Land before #1.\nLand after #4.", 4: "Land after #2."},
            {(2, 1)},
            bases={2: 1},
        )
        # 4's branch is updated from 2's, which has 1's commits, so 4 lands after 1.
        self.assertEqual(model.cyclic, [1, 2, 4])
        self.assertEqual(model.cycle_affected, {1, 2, 4})
        self.assertEqual(model.update_cycle_affected, {2, 4})

    def test_textual_conflicts_include_update_neighbors(self):
        """The cell keeps a conflict with the branch that a PR's branch is updated from."""
        model = self.model(
            {1: "", 2: "Land before #1.", 3: ""}, {(2, 1), (3, 1), (3, 2)}, bases={2: 1, 3: 2}
        )
        model.repo.master_conflicts = {}
        model.repo.pair_conflicts = {(1, 3): ["a.txt"], (2, 3): ["b.txt"]}
        model.repo.link = lambda n, **_: f"#{n}"
        model.excluded = set()
        cfg = {"repos": {model.repo.name: {}}}
        self.assertEqual(
            pr_status.textual_conflicts(model, cfg, 3), "`a.txt` with #1; `b.txt` with #2"
        )

    def test_branch_contains_for_fix(self):
        """The cell says whether a fix's branch has its base PR's current commits."""
        model = self.model({1: "", 2: "Land before #1."}, {(2, 1)}, bases={2: 1})
        model.repo.link = lambda n, **_: f"#{n}"
        with mock.patch.object(model, "head_status", return_value="newest"):
            self.assertEqual(pr_status.branch_contains(model, 2), "no (lacks #1's newest commits)")
        self.assertEqual(pr_status.branch_contains(model, 1), "not applicable")

    def test_fix_documents_landing_order(self):
        """The cells and sections that describe prerequisites follow the landing order."""
        model = self.model({1: "", 2: "Land before #1."}, {(2, 1)}, bases={2: 1})
        model.repo.master_conflicts = {}
        model.repo.pair_conflicts = {}
        model.repo.link = lambda n, **_: f"#{n}"
        model.repo.links = lambda ns, **_: pr_status.and_list(f"#{n}" for n in sorted(ns))
        model.repo.prs[2]["assignees"] = []
        self.assertEqual(pr_status.depends_on(model, 1), "#2 (fix)")
        self.assertEqual(pr_status.needed_by(model, 2), "#1 (lands into its branch)")
        self.assertEqual(pr_status.needed_by(model, 1), "")
        self.assertEqual(
            pr_status.gen_prerequisites(model, None)[-2],
            "Prerequisites with no prerequisite of their own:"
            " #2 (needed by #1 (lands into its branch)).",
        )
        # The base PR's branch does not contain its fix's commits, and need not.
        with mock.patch.object(model, "head_status", side_effect=AssertionError):
            self.assertEqual(
                pr_status.dependency_cells(model, 1), ["#2 (fix)", "yes", "not applicable"]
            )

    def test_pr_that_builds_on_base_pr_is_not_marked(self):
        """The cells of a PR that builds on its base PR, and of the base PR, have no marks."""
        model = self.model({1: "", 2: ""}, {(2, 1)}, bases={2: 1})
        model.repo.master_conflicts = {}
        model.repo.pair_conflicts = {}
        model.repo.link = lambda n, **_: f"#{n}"
        self.assertEqual(pr_status.depends_on(model, 2), "#1")
        self.assertEqual(pr_status.needed_by(model, 1), "#2")

    def test_details_of_cycle(self):
        """The details list each PR in or after a cycle, with its prerequisites and a red arrow.

        No PR has a direct prerequisite, because each member of a cycle covers the others, so
        whether a description states one is not applicable.
        """
        model = self.model(
            {1: "Land after #2.", 2: "Land after #3.", 3: "Land after #1.", 4: "Land after #1."},
            set(),
        )
        model.repo.master_conflicts = {}
        model.repo.pair_conflicts = {}
        model.repo.show_author = False
        model.repo.link = lambda n, **_: f"#{n}"
        for pr in model.repo.prs.values():
            pr.update(title=f"Title {pr['headRefName']}", assignees=[])
        cfg = {"repos": {"owner/repo": {}}}
        with mock.patch.object(pr_status, "branch_contains", return_value="yes"):
            lines = pr_status.gen_details(model, cfg, None)
        arrow = pr_status.CYCLE_MARK
        self.assertEqual(
            [line for line in lines if line.startswith("| #")],
            [
                f"| #1 Title b1 | | #2 and #3 {arrow} | not applicable | yes |",
                f"| #2 Title b2 | | #1 and #3 {arrow} | not applicable | yes |",
                f"| #3 Title b3 | | #1 and #2 {arrow} | not applicable | yes |",
                f"| #4 Title b4 | | #1, #2, and #3 {arrow} | not applicable | yes |",
            ],
        )

    def test_containment_is_dependency(self):
        """A PR whose branch contains another's commits depends on it."""
        model = self.model({1: "", 2: ""}, {(1, 2)})
        self.assertEqual(model.blocked(), [1])

    def test_land_with_containment_is_not_dependency(self):
        """A PR does not depend on its land-with partner, even if it contains its commits."""
        for bodies in ({1: "Land with #2.", 2: ""}, {1: "", 2: "Land with #1."}):
            model = self.model(bodies, {(1, 2)})
            self.assertEqual(model.blocked(), [])

    def test_dependency_on_pr_covers_its_land_with_partner(self):
        """A dependency on a land-with partner is not direct if the PR contains the partner."""
        model = self.model({1: "Land with #2.", 2: "", 3: ""}, {(1, 2), (3, 1), (3, 2)})
        self.assertEqual(model.direct[3], {1})
        self.assertEqual(model.all_deps[3], {1, 2})

    def test_unit_members_share_prerequisites(self):
        """Each member of a unit depends on the prerequisites of every member."""
        model = self.model({1: "Land with #2.", 2: "Land with #3.", 3: "", 4: ""}, {(3, 4)})
        self.assertEqual(model.blocked(), [1, 2, 3])
        self.assertEqual(model.direct, {1: {4}, 2: {4}, 3: {4}, 4: set()})

    def test_unit_spans_repositories(self):
        """A unit's members in different repositories share their prerequisites."""
        a = self.raw_model({1: "Land with other/repo#5.", 2: ""}, set())
        b = self.raw_model(
            {5: "Land after #6.", 6: "", 7: "Land with owner/repo#2."}, set(), "other/repo"
        )
        pr_status.unite_partners([a, b])
        self.assertEqual(a.blocked(), [1])
        self.assertEqual(a.external[1], ["other/repo#6"])
        self.assertEqual(b.blocked(), [5])
        self.assertEqual(b.external[7], [])

    def test_cycle_affects_its_dependents(self):
        """A cycle affects its members and the PRs that depend on them, but no prerequisite."""
        model = self.model(
            {1: "Land after #2.", 2: "Land after #1.", 3: "Land after #1.", 4: ""}, {(1, 4)}
        )
        self.assertEqual(model.cyclic, [1, 2])
        self.assertEqual(model.cycle_affected, {1, 2, 3})

    def test_cycle_is_blocked(self):
        """The PRs in or after a cycle are blocked, even with no direct prerequisite."""
        model = self.model(
            {1: "Land after #2.", 2: "Land after #3.", 3: "Land after #1.", 4: "Land after #1."},
            set(),
        )
        self.assertEqual(model.direct, {1: set(), 2: set(), 3: set(), 4: set()})
        self.assertEqual(model.blocked(), [1, 2, 3, 4])
        self.assertEqual(model.unblocked(), [])
        self.assertEqual(model.independent(), [])

    def conflicting_model(self):
        """Return the model of open PRs 1 to 4, whose branches conflict.

        PR 1 depends on 2, which depends on 3; PR 4 depends on 3.  PRs 1 and 3 conflict with
        the default branch in c.txt.  PR 2 conflicts with 1 in b.txt and with 3 in a.txt, and
        PR 1 conflicts with 3 in c.txt.

        Returns:
            The model, whose repository has no review threads and no CI results.
        """
        model = self.model(
            {1: "Land after #2.", 2: "Land after #3.", 3: "", 4: "Land after #3."}, set()
        )
        repo = model.repo
        repo.reviews_and_ci = pr_status.ReviewsAndCi({}, {}, set(), set(), {})
        repo.master_conflicts = {1: ["c.txt"], 3: ["c.txt"]}
        repo.pair_conflicts = {(1, 2): ["b.txt"], (1, 3): ["c.txt"], (2, 3): ["a.txt"]}
        repo.link = lambda n, **_: f"#{n}"
        repo.links = lambda ns, **_: pr_status.and_list(f"#{n}" for n in sorted(ns))
        repo.failed_link = lambda n: f"[❌](checks/{n})"
        return model

    def test_unresolved_threads_shows_conflict_with_direct_prerequisite(self):
        """The cell shows 🔀 only if merging the default branch or a direct prerequisite conflicts.

        PR 1's conflict with 3 is not with a direct prerequisite.  2 vs 3 is reported for 2,
        the dependent, not for 3.
        """
        model = self.conflicting_model()
        self.assertEqual(
            [model.unresolved_threads(n) for n in (1, 2, 3, 4)], ["🔀", "🔀", "🔀", ""]
        )
        model.repo.master_conflicts = {}
        model.repo.pair_conflicts = {(1, 3): ["c.txt"], (2, 3): ["a.txt"]}
        self.assertEqual([model.unresolved_threads(n) for n in (1, 2, 3, 4)], ["", "🔀", "", ""])

    def test_unresolved_threads_separates_parts_by_one_space(self):
        """The cell's parts are separated by one space, with none at either end."""
        model = self.conflicting_model()
        model.repo.reviews_and_ci = pr_status.ReviewsAndCi(
            {1: 2, 4: 1}, {1: [None], 2: [None]}, {1, 4}, {3}, {}
        )
        self.assertEqual(
            [model.unresolved_threads(n) for n in (1, 2, 3, 4)],
            ["2 [❌](checks/1) 🔀", "[❌](checks/2) 🔀", "🔀", "1 ✅"],
        )

    def test_unresolved_threads_shows_skipped_ci(self):
        """The cell shows a red X for a PR whose CI was skipped due to conflicts that it lacks.

        PR 1 conflicts with the default branch, and PR 2 conflicts with its direct
        prerequisite, so their cells show only 🔀.  PR 4 has no conflict.
        """
        model = self.conflicting_model()
        skipped = {n: [JOB_URL] for n in (1, 2, 4)}
        model.repo.reviews_and_ci = pr_status.ReviewsAndCi({}, {}, set(), set(), skipped)
        self.assertEqual(
            [model.unresolved_threads(n) for n in (1, 2, 3, 4)],
            ["🔀", "🔀", "🔀", "[❌](checks/4)"],
        )

    def test_unresolved_threads_shows_one_mark_for_failed_and_skipped_ci(self):
        """The cell shows one red X for a PR with both a failed check and a skipped one."""
        model = self.conflicting_model()
        model.repo.reviews_and_ci = pr_status.ReviewsAndCi(
            {}, {4: ["failed"]}, set(), set(), {4: [JOB_URL]}
        )
        self.assertEqual(model.unresolved_threads(4), "[❌](checks/4)")

    def test_unresolved_threads_omits_resolved_and_outdated_threads(self):
        """The cell counts only the threads that are neither resolved nor outdated."""

        def pr(n, *threads):
            return {
                "number": n,
                "reviewThreads": {
                    "pageInfo": {"hasNextPage": False},
                    "nodes": [
                        {"isResolved": resolved, "isOutdated": outdated}
                        for resolved, outdated in threads
                    ],
                },
                "commits": {"nodes": []},
            }

        current, outdated = (False, False), (False, True)
        resolved, resolved_outdated = (True, False), (True, True)
        prs = [
            pr(1, current, outdated, resolved, current, resolved_outdated),
            pr(2, outdated, outdated),
            pr(3, resolved, resolved_outdated),
            pr(4),
        ]
        model = self.conflicting_model()
        model.repo.master_conflicts = {}
        model.repo.pair_conflicts = {}
        with mock.patch.object(pr_status, "paginated_query", return_value=prs):
            model.repo.reviews_and_ci = pr_status.read_reviews_and_ci(REPO)
        self.assertEqual([model.unresolved_threads(n) for n in (1, 2, 3, 4)], ["2", "", "", ""])

    def test_unresolved_threads_shows_cycle(self):
        """The cell shows a red clockwise arrow for a PR in, or after, a cycle of dependencies."""
        model = self.conflicting_model()
        model.cycle_affected = {2, 4}
        self.assertEqual(
            [model.unresolved_threads(n) for n in (1, 2, 3, 4)],
            ["🔀", "🔀 " + pr_status.CYCLE_MARK, "🔀", pr_status.CYCLE_MARK],
        )

    def test_unresolved_threads_shows_unknown_reviews_and_ci(self):
        """The cell shows "?" for the threads and CI results if GitHub could not say them."""
        model = self.conflicting_model()
        model.repo.reviews_and_ci = pr_status.ReviewsAndCi({}, {}, set(), set(), {}, known=False)
        self.assertEqual(
            [model.unresolved_threads(n) for n in (1, 2, 3, 4)], ["? 🔀", "? 🔀", "? 🔀", "?"]
        )

    def test_read_reviews_and_ci_reads_ci_results(self):
        """Each PR's CI is failed, passed, absent, or neither, according to its rollup."""

        def pr(n, rollup, commits=True):
            commit = {"commit": {"statusCheckRollup": rollup}}
            return {
                "number": n,
                "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []},
                "commits": {"nodes": [commit] if commits else []},
            }

        def rollup(state, *contexts):
            return {
                "state": state,
                "contexts": {"pageInfo": {"hasNextPage": False}, "nodes": list(contexts)},
            }

        prs = [
            pr(
                1,
                rollup(
                    "FAILURE",
                    {"status": "COMPLETED", "conclusion": "FAILURE", "detailsUrl": JOB_URL},
                    {"status": "COMPLETED", "conclusion": "SUCCESS", "detailsUrl": "ok"},
                    {"state": "ERROR", "targetUrl": None},
                    {"state": "FAILURE", "targetUrl": STATUS_URL},
                ),
            ),
            pr(2, rollup("SUCCESS", {"status": "COMPLETED", "conclusion": "SUCCESS"})),
            pr(3, rollup("PENDING", {"status": "IN_PROGRESS", "conclusion": None})),
            pr(4, None),
            pr(5, None, commits=False),
        ]
        with mock.patch.object(pr_status, "paginated_query", return_value=prs):
            result = pr_status.read_reviews_and_ci(REPO)
        self.assertEqual(
            [result.ci_state(n) for n in (1, 2, 3, 4, 5)],
            ["failed", "passed", "pending", "none", "none"],
        )
        self.assertEqual(result.ci_failed, {1: [JOB_URL, None, STATUS_URL]})

    def test_failed_check_urls_of_cancelled_checks(self):
        """A cancelled check failed only if its workflow run failed and no other check says so."""

        def check(conclusion, suite_id, suite_conclusion, url):
            return {
                "status": "COMPLETED",
                "conclusion": conclusion,
                "detailsUrl": url,
                "checkSuite": {"id": suite_id, "conclusion": suite_conclusion},
            }

        # GitHub never assigned a runner to the job, so the job is cancelled and its run failed.
        no_runner = check("CANCELLED", "A", "FAILURE", JOB_URL)
        passed = check("SUCCESS", "A", "FAILURE", "passed")
        self.assertEqual(pr_status.failed_check_urls([passed, no_runner]), [JOB_URL])
        # A failure in another workflow run does not explain the failure of this one.
        other_failed = check("FAILURE", "B", "FAILURE", "other")
        self.assertEqual(pr_status.failed_check_urls([other_failed, no_runner]), ["other", JOB_URL])
        # The failure of one job of a matrix cancelled the other.
        failed = check("FAILURE", "A", "FAILURE", "failed")
        self.assertEqual(pr_status.failed_check_urls([no_runner, failed]), ["failed"])
        # The whole run was cancelled, or another of its jobs is still running.
        for suite_conclusion in ("CANCELLED", None):
            with self.subTest(suite_conclusion=suite_conclusion):
                cancelled = check("CANCELLED", "A", suite_conclusion, JOB_URL)
                self.assertEqual(pr_status.failed_check_urls([cancelled]), [])

    def test_check_skipped_due_to_merge_conflicts(self):
        """A check that Azure Pipelines skipped due to merge conflicts did not fail or pass."""

        def pr(n, *checks):
            rollup = {
                "state": "FAILURE",
                "contexts": {"pageInfo": {"hasNextPage": False}, "nodes": list(checks)},
            }
            return {
                "number": n,
                "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []},
                "commits": {"nodes": [{"commit": {"statusCheckRollup": rollup}}]},
            }

        def action_required(title):
            return {
                "status": "COMPLETED",
                "conclusion": "ACTION_REQUIRED",
                "title": title,
                "detailsUrl": JOB_URL,
            }

        passed = {"status": "COMPLETED", "conclusion": "SUCCESS", "title": "Finished"}
        skipped = action_required("Skipped due to merge conflicts")
        failed = {"status": "COMPLETED", "conclusion": "FAILURE", "detailsUrl": "failed"}
        prs = [
            pr(1, passed, skipped),
            pr(2, skipped, failed),
            pr(3, action_required("Approve the workflow")),
            pr(4, action_required(None)),
        ]
        with mock.patch.object(pr_status, "paginated_query", return_value=prs):
            result = pr_status.read_reviews_and_ci(REPO)
        self.assertEqual(result.ci_failed, {2: ["failed"], 3: [JOB_URL], 4: [JOB_URL]})
        self.assertEqual(result.ci_skipped, {1: [JOB_URL], 2: [JOB_URL]})
        self.assertEqual(result.ci_state(1), "pending")

    def test_check_fields_select_the_title(self):
        """The queries ask for the title that failed_check_urls reads."""
        for query in (pr_status.REVIEW_THREADS_QUERY, pr_status.PR_CHECKS_QUERY):
            self.assertRegex(query, r"\.\.\. on CheckRun \{[^{}]* title ")

    def test_check_fields_select_the_workflow_run(self):
        """The queries ask for the check suite that failed_check_urls reads."""
        for query in (pr_status.REVIEW_THREADS_QUERY, pr_status.PR_CHECKS_QUERY):
            self.assertIn("checkSuite { id conclusion }", query)

    def test_read_reviews_and_ci_reads_checks_beyond_the_first_page(self):
        """A PR whose failed check is not among its first 100 checks has failed CI."""
        passed = {"status": "COMPLETED", "conclusion": "SUCCESS", "detailsUrl": "ok"}
        failed = {"status": "COMPLETED", "conclusion": "FAILURE", "detailsUrl": JOB_URL}
        pr = {
            "number": 1,
            "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []},
            "commits": {
                "nodes": [
                    {
                        "commit": {
                            "statusCheckRollup": {
                                "state": "FAILURE",
                                "contexts": {
                                    "pageInfo": {"hasNextPage": True},
                                    "nodes": [passed] * 100,
                                },
                            }
                        }
                    }
                ]
            },
        }

        def paginated_query(_repo, query, _jq, *fields):
            if query == pr_status.PR_CHECKS_QUERY:
                self.assertEqual(fields, ("number=1",))
                return [passed] * 100 + [failed]
            return [pr]

        with mock.patch.object(pr_status, "paginated_query", side_effect=paginated_query):
            result = pr_status.read_reviews_and_ci(REPO)
        self.assertEqual(result.ci_state(1), "failed")
        self.assertEqual(result.ci_failed, {1: [JOB_URL]})

    def test_ci_state_is_unknown_if_github_could_not_say(self):
        """Every PR's CI state is "unknown" if GitHub could not say the CI results."""
        reviews_and_ci = pr_status.ReviewsAndCi({}, {1: [None]}, {2}, {3}, {}, known=False)
        self.assertEqual([reviews_and_ci.ci_state(n) for n in (1, 2, 3, 4)], ["unknown"] * 4)

    def test_load_reviews_and_ci_survives_github_failure(self):
        """A failure to ask GitHub yields unknown reviews and CI results, and a warning."""
        error = pr_status.CommandError(1, ["gh"], "", "HTTP 502: Bad Gateway\n")
        with (
            mock.patch.object(pr_status, "paginated_query", side_effect=error),
            mock.patch("sys.stderr") as stderr,
        ):
            result = pr_status.load_reviews_and_ci(REPO)
        self.assertEqual(result, pr_status.ReviewsAndCi({}, {}, set(), set(), {}, known=False))
        written = "".join(call.args[0] for call in stderr.write.call_args_list)
        self.assertIn("cannot read the review threads and CI results of owner/repo", written)
        self.assertIn("HTTP 502: Bad Gateway", written)

    def test_depends_on_marks_conflicting_direct_prerequisites(self):
        """The cell shows 🔀 after each conflicting direct prerequisite, or else after master."""
        model = self.conflicting_model()
        self.assertEqual(
            [pr_status.depends_on(model, n) for n in (1, 2, 4)],
            ["#2 🔀 (and transitively #3)", "#3 🔀", "#3"],
        )
        model.repo.pair_conflicts = {(1, 3): ["c.txt"], (2, 3): ["a.txt"]}
        self.assertEqual(
            pr_status.depends_on(model, 1), "#2 (and transitively #3) (and `master` 🔀)"
        )

    def test_textual_conflicts_names_routine_conflicts_with_master(self):
        """The cell names the default branch if PR 3 conflicts with it only in routine files."""
        model = self.conflicting_model()
        cfg = {"repos": {model.repo.name: {"routine_files": ["a.txt"]}}}
        model.repo.master_conflicts[3] = ["a.txt"]
        self.assertEqual(
            pr_status.textual_conflicts(model, cfg, 3),
            "`c.txt` with #1; routine files in `master` 🔀",
        )
        model.repo.master_conflicts[3] = ["a.txt", "c.txt"]
        self.assertEqual(pr_status.textual_conflicts(model, cfg, 3), "`c.txt` with `master`")


class HighlightTest(unittest.TestCase):
    """Tests for highlight_selection, resolve_pr_names, needed_to_land, and highlight."""

    def models(self):
        """Build models of two repositories, whose PRs depend on each other's.

        Returns:
            The models.
        """
        with mock.patch.dict(pr_status.EXTERNAL_STATE, {"other/repo#5": "open"}):
            a = ModelTest.raw_model(
                {1: "Land after #2.", 2: "Land after other/repo#5.", 3: "", 4: "Land after #1."},
                set(),
            )
        b = ModelTest.raw_model({5: "Land after #6.", 6: "", 7: ""}, set(), "other/repo")
        pr_status.unite_partners([a, b])
        return [a, b]

    def test_resolves_names(self):
        """A PR is named by its repository's GitHub slug, name, or reference prefix."""
        models = self.models()
        self.assertEqual(
            pr_status.highlight_selection(models, ["Owner/Repo#1, other/repo#5", "other/repo#6"]),
            {("owner/repo", 1), ("other/repo", 5), ("other/repo", 6)},
        )

    def test_selects_bottleneck(self):
        """The word "bottleneck" selects the PR that starts each longest path of prerequisites."""
        models = self.models()
        self.assertEqual(
            pr_status.highlight_selection(models, ["bottleneck"]),
            {("owner/repo", 2), ("other/repo", 6)},
        )
        self.assertEqual(
            pr_status.highlight_selection(models, ["Bottleneck,other/repo#7"]),
            {("owner/repo", 2), ("other/repo", 6), ("other/repo", 7)},
        )

    def test_deepest_roots(self):
        """Each PR that starts a longest path of prerequisites is a deepest root."""
        model = ModelTest.raw_model(
            {
                1: "",
                2: "",
                3: "Land after #1.\nLand after #2.",
                4: "Land after #3.",
                5: "Land after #2.",
                6: "",
                7: "Land after #6.",
                8: "",
            },
            set(),
        )
        pr_status.unite_partners([model])
        self.assertEqual(model.deepest_roots(), {1, 2})
        empty = ModelTest.raw_model({1: "", 2: ""}, set())
        pr_status.unite_partners([empty])
        self.assertEqual(empty.deepest_roots(), set())

    def test_selecting_highlight_words(self):
        """Words that no longer select a PR are dropped, with a warning about each."""
        models = self.models()
        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr):
            words = pr_status.selecting_highlight_words(
                models, ["Bottleneck, owner/repo#9", "other/repo#5 third/repo#1"], {}, []
            )
        self.assertEqual(words, ["Bottleneck", "other/repo#5"])
        self.assertEqual(
            pr_status.highlight_selection(models, words),
            {("owner/repo", 2), ("other/repo", 5), ("other/repo", 6)},
        )
        warnings = stderr.getvalue().splitlines()
        self.assertEqual(len(warnings), 2)
        self.assertIn("owner/repo#9 is not an open PR of owner/repo", warnings[0])
        self.assertIn("no longer highlights third/repo#1", warnings[1])

    def test_selecting_highlight_words_of_omitted_repository(self):
        """A word that names a PR of an omitted repository is kept, without a warning."""
        cfg = {"repos": {"gone": {"gh": "Org/Gone", "prefix": "g#"}}}
        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr):
            words = pr_status.selecting_highlight_words(
                self.models(), ["gone#3 org/gone#4 G#5 other/repo#5 third/repo#1"], cfg, ["gone"]
            )
        self.assertEqual(words, ["gone#3", "org/gone#4", "G#5", "other/repo#5"])
        self.assertEqual(len(stderr.getvalue().splitlines()), 1)
        self.assertIn("no longer highlights third/repo#1", stderr.getvalue())

    def test_alias_of_loaded_and_omitted_repository(self):
        """A word whose repository part names a loaded and an omitted repository is rejected."""
        cfg = {"repos": {"gone": {"gh": "Org/Gone", "prefix": "repo#"}}}
        models = self.models()
        with self.assertRaisesRegex(ValueError, "Org/Gone"):
            pr_status.names_omitted_repository("repo#1", models, cfg, ["gone"])
        self.assertTrue(pr_status.names_omitted_repository("gone#1", models, cfg, ["gone"]))
        self.assertFalse(pr_status.names_omitted_repository("other/repo#5", models, cfg, ["gone"]))
        cfg = {"repos": {"gone": {"gh": "Org/Gone", "prefix": "owner/repo#"}}}
        with self.assertRaisesRegex(ValueError, "names owner/repo and Org/Gone"):
            pr_status.names_omitted_repository("owner/repo#1", models, cfg, ["gone"])
        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr):
            words = pr_status.selecting_highlight_words(
                models, ["owner/repo#1 gone#3"], cfg, ["gone"]
            )
        self.assertEqual(words, ["gone#3"])
        self.assertIn("no longer highlights owner/repo#1", stderr.getvalue())

    def test_rejects_bad_names(self):
        """A name must name one repository and an open PR of it."""
        models = self.models()
        for name in ("repo#1", "third/repo#1", "owner/repo#9", "owner/repo", "owner/repo#x"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                pr_status.resolve_pr_names(models, [name])

    def test_transitive_prerequisites_span_repositories(self):
        """The prerequisites of a PR include its transitive ones, in any repository."""
        self.assertEqual(
            pr_status.needed_to_land(self.models(), {("owner/repo", 1)}),
            {("owner/repo", 1), ("owner/repo", 2), ("other/repo", 5), ("other/repo", 6)},
        )

    def test_land_with_partners(self):
        """A PR's land-with partners, in any repository, must land with it."""
        a = ModelTest.raw_model({1: "Land with #2.", 2: "", 3: "", 4: ""}, set())
        b = ModelTest.raw_model(
            {5: "Land with owner/repo#2.", 6: "", 7: "Land after #5."}, {(5, 6)}, "other/repo"
        )
        pr_status.unite_partners([a, b])
        self.assertEqual(
            pr_status.needed_to_land([a, b], {("owner/repo", 1)}),
            {("owner/repo", 1), ("owner/repo", 2), ("other/repo", 5), ("other/repo", 6)},
        )

    def test_highlights_links(self):
        """A link to a highlighted PR, in this or another repository, is highlighted."""
        repo = pr_status.Repo(
            "repo",
            {
                "gh": "Owner/Repo",
                "clone": "/base/repo",
                "prefix": "#",
                "label": "repo",
                "node_prefix": "pr",
                "default_branch": "master",
            },
        )
        with mock.patch.object(pr_status, "HIGHLIGHTED", {("owner/repo", 1), ("other/repo", 5)}):
            self.assertEqual(
                repo.link(1),
                '<span style="background-color:#fcc">'
                "**[#1](https://github.com/Owner/Repo/pull/1)**</span>",
            )
            self.assertEqual(repo.link(2), "[#2](https://github.com/Owner/Repo/pull/2)")
            self.assertEqual(
                pr_status.external_link(types.SimpleNamespace(by_gh={}), "other/repo#5"),
                '<span style="background-color:#fcc">'
                "**[other/repo#5](https://github.com/other/repo/pull/5)**</span>",
            )


class DependsOnTest(unittest.TestCase):
    """Tests for depends_on."""

    @staticmethod
    def repo(gh, failed, prefix="#"):
        """Build a Repo whose CI results are loaded.

        Args:
            gh: a GitHub slug, such as "ORG/REPO".
            failed: a map from the number of each PR whose CI failed to the URLs of its
                failed checks, as ReviewsAndCi.ci_failed.
            prefix: the repository's prefix, such as "#" or "repo#".

        Returns:
            A Repo with GitHub slug gh and the given prefix, whose PRs in failed failed CI.
        """
        repo = pr_status.Repo(
            gh,
            {
                "gh": gh,
                "clone": "/base/repo",
                "prefix": prefix,
                "label": gh,
                "node_prefix": "pr",
                "default_branch": "master",
            },
        )
        repo.reviews_and_ci = pr_status.ReviewsAndCi({}, failed, set(), set(), {})
        return repo

    def prerequisites_model(self, prefix="#", other_prefix="#"):
        """Build a model in which #1 depends on #2, which depends on #3 and other/repo#5.

        Args:
            prefix: the prefix of owner/repo, such as "#" or "repo#".
            other_prefix: the prefix of other/repo, such as "#" or "other#".

        Returns:
            The model of owner/repo, united with the model of other/repo, in which the CI of
            #3 and of other/repo#5 failed.  One check of #3 failed, whose page is JOB_URL;
            two checks of other/repo#5 failed.
        """
        repo = self.repo("owner/repo", {3: [JOB_URL]}, prefix)
        repo.prs = {
            n: {"body": body, "baseRefName": "master", "owner": "owner", "headRefName": f"b{n}"}
            for n, body in {
                1: "Land after #2.",
                2: "Land after #3.\nLand after other/repo#5.",
                3: "",
            }.items()
        }
        other = self.repo("other/repo", {5: [JOB_URL, None]}, other_prefix)
        other.prs = {
            5: {"body": "", "baseRefName": "master", "owner": "owner", "headRefName": "b5"}
        }
        with mock.patch.dict(pr_status.EXTERNAL_STATE, {"other/repo#5": "open"}):
            model = pr_status.Model(repo, {"repos": {"owner/repo": {}}})
        other_model = pr_status.Model(other, {"repos": {"other/repo": {}}})
        pr_status.unite_partners([model, other_model])
        return model

    @staticmethod
    def link(gh, n):
        """Return the link that depends_on makes to a PR.

        Returns:
            A Markdown link to PR n of the repository whose GitHub slug is gh, such as
            "owner/repo".
        """
        return f"[{'#' if gh == 'owner/repo' else gh + '#'}{n}](https://github.com/{gh}/pull/{n})"

    def test_marks_failed_prerequisites(self):
        """A direct, transitive, or external prerequisite whose CI failed has a red X.

        The red X links to the failed check, or to the Checks tab if more than one failed.
        """
        model = self.prerequisites_model()
        link = self.link
        failed3 = f"[❌]({JOB_URL})"
        failed5 = "[❌](https://github.com/other/repo/pull/5/checks)"
        self.assertEqual(
            pr_status.depends_on(model, 2, mark_failed=True),
            f"{link('owner/repo', 3)} {failed3} and {link('other/repo', 5)} {failed5}",
        )
        self.assertEqual(
            pr_status.depends_on(model, 1, mark_failed=True),
            f"{link('owner/repo', 2)} (and transitively {link('owner/repo', 3)} {failed3})",
        )
        self.assertEqual(
            pr_status.depends_on(model, 2),
            f"{link('owner/repo', 3)} and {link('other/repo', 5)}",
        )

    def test_failed_link_targets_the_only_failed_check(self):
        """The red X links to the failed check only if it is the only one and has a page."""
        repo = self.repo("owner/repo", {1: [JOB_URL], 2: [JOB_URL, JOB_URL], 3: [None]})
        checks = "https://github.com/owner/repo/pull/{}/checks".format
        self.assertEqual(
            [repo.failed_link(n) for n in (1, 2, 3)],
            [f"[❌]({JOB_URL})", f"[❌]({checks(2)})", f"[❌]({checks(3)})"],
        )

    def test_failed_link_targets_the_skipped_check(self):
        """The red X links to the skipped check only if no check failed."""
        repo = self.repo("owner/repo", {2: ["https://ci.example.com/failed"]})
        repo.reviews_and_ci.ci_skipped.update({1: [JOB_URL], 2: [JOB_URL]})
        self.assertEqual(
            [repo.failed_link(n) for n in (1, 2)],
            [f"[❌]({JOB_URL})", "[❌](https://ci.example.com/failed)"],
        )

    def test_failed_link_encodes_characters_that_end_a_link_target(self):
        """The red X's link target percent-encodes spaces and parentheses."""
        repo = self.repo("owner/repo", {1: ["https://ci.example.com/build (42)"]})
        self.assertEqual(repo.failed_link(1), "[❌](https://ci.example.com/build%20%2842%29)")

    def test_failed_link_targets_the_failed_job_of_a_failed_azure_build(self):
        """The red X links to the failed Azure Pipelines job, whose build also failed.

        The build counts as a failed check if no job of it failed, or if another check failed.
        """
        other_build = AZURE_BUILD_URL.replace("20808", "20809")
        repo = self.repo(
            "owner/repo",
            {
                1: [AZURE_BUILD_URL, AZURE_JOB_URL],
                2: [AZURE_JOB_URL, AZURE_BUILD_URL],
                3: [AZURE_BUILD_URL],
                4: [other_build, AZURE_JOB_URL],
                5: [AZURE_BUILD_URL, AZURE_JOB_URL, JOB_URL],
            },
        )
        checks = "https://github.com/owner/repo/pull/{}/checks".format
        self.assertEqual(
            [repo.failed_link(n) for n in (1, 2, 3, 4, 5)],
            [
                f"[❌]({AZURE_JOB_URL})",
                f"[❌]({AZURE_JOB_URL})",
                f"[❌]({AZURE_BUILD_URL})",
                f"[❌]({checks(4)})",
                f"[❌]({checks(5)})",
            ],
        )

    def test_table_cells_omit_prefix_of_same_repository(self):
        """A cell names a PR of its own repository as "#N", and another's with its prefix."""
        model = self.prerequisites_model("repo#", "other#")
        url = "https://github.com/{}/pull/{}".format
        self.assertEqual(
            pr_status.depends_on(model, 2, short=True),
            f"[#3]({url('owner/repo', 3)}) and [other#5]({url('other/repo', 5)})",
        )
        self.assertEqual(
            pr_status.depends_on(model, 2),
            f"[repo#3]({url('owner/repo', 3)}) and [other#5]({url('other/repo', 5)})",
        )
        self.assertEqual(
            pr_status.needed_by(model, 3, short=True),
            f"[#2]({url('owner/repo', 2)}) (and transitively [#1]({url('owner/repo', 1)}))",
        )
        with mock.patch.object(model, "head_status", return_value="newest"):
            self.assertEqual(
                pr_status.dependency_cells(model, 2),
                [
                    f"[#3]({url('owner/repo', 3)}) and [other#5]({url('other/repo', 5)})",
                    "yes",
                    f"no (lacks [#3]({url('owner/repo', 3)})'s newest commits)",
                ],
            )
        for pr in model.repo.prs.values():
            pr["assignees"] = []
        lines = pr_status.gen_prerequisites(model, None)
        self.assertEqual(
            lines[-2],
            f"Prerequisites with no prerequisite of their own: [repo#3]({url('owner/repo', 3)})"
            f" (needed by [repo#2]({url('owner/repo', 2)})"
            f" (and transitively [repo#1]({url('owner/repo', 1)}))).",
        )

    def test_other_repository_without_prefix_is_named_by_slug(self):
        """A PR of another repository whose prefix is "#" is named by its GitHub slug."""
        model = self.prerequisites_model("repo#", "#")
        self.assertEqual(
            pr_status.depends_on(model, 2, short=True),
            "[#3](https://github.com/owner/repo/pull/3)"
            " and [other/repo#5](https://github.com/other/repo/pull/5)",
        )

    def test_marks_prerequisites_whose_ci_is_unknown(self):
        """An open prerequisite has a "?" if GitHub could not say what its CI results are."""
        model = self.prerequisites_model()
        for m in model.by_gh.values():
            m.repo.reviews_and_ci = pr_status.ReviewsAndCi({}, {}, set(), set(), {}, known=False)
        link = self.link
        self.assertEqual(
            pr_status.depends_on(model, 2, mark_failed=True),
            f"{link('owner/repo', 3)} ? and {link('other/repo', 5)} ?",
        )
        self.assertEqual(
            pr_status.depends_on(model, 1, mark_failed=True),
            f"{link('owner/repo', 2)} ? (and transitively {link('owner/repo', 3)} ?)",
        )


class ShellWordTest(unittest.TestCase):
    """Tests for shell_word."""

    def test_quotes_only_when_needed(self):
        """A "#" within a word needs no quoting, but one that starts a word does."""
        self.assertEqual(pr_status.shell_word("repo#100"), "repo#100")
        self.assertEqual(pr_status.shell_word("#100"), "'#100'")
        self.assertEqual(pr_status.shell_word("a#1, b#2"), "'a#1, b#2'")


def completed(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    """Return the result of a command, as subprocess.run would, for a mock of it.

    Returns:
        A CompletedProcess with the given exit status and output.
    """
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class RunTest(unittest.TestCase):
    """Tests for run."""

    def run_with(self, cmd: list[str], *results: subprocess.CompletedProcess):
        """Run cmd with run, with subprocess.run returning results in turn and no waiting.

        Returns:
            The output of run, or the CommandError that it raised; and the mock of
            subprocess.run.
        """
        with (
            mock.patch.object(pr_status.subprocess, "run", side_effect=results) as sub,
            mock.patch.object(pr_status, "time") as clock,
            mock.patch.object(pr_status, "GH_RETRIES_EXHAUSTED", self.exhausted),
            mock.patch("sys.stderr") as self.stderr,
        ):
            self.sleep = clock.sleep
            try:
                outcome = pr_status.run(cmd)
            except pr_status.CommandError as error:
                outcome = error
            self.exhausted = pr_status.GH_RETRIES_EXHAUSTED
        return outcome, sub

    def setUp(self):
        """Start with no gh command that failed even after every retry."""
        self.exhausted = False

    def written(self):
        """Return what the last run_with wrote to standard error.

        Returns:
            The text, concatenated.
        """
        return "".join(call.args[0] for call in self.stderr.write.call_args_list)

    def test_error_message_includes_standard_error(self):
        """The message of a failed command says why it failed."""
        outcome, sub = self.run_with(
            ["gh", "api"], completed(1, stderr="HTTP 401: Bad credentials\n")
        )
        self.assertIsInstance(outcome, subprocess.CalledProcessError)
        self.assertIn("HTTP 401: Bad credentials", str(outcome))
        self.assertEqual(sub.call_count, 1)

    def test_transient_gh_failure_is_retried(self):
        """A gh command that fails with a transient error is run again."""
        outcome, sub = self.run_with(
            ["gh", "api", "graphql"],
            completed(1, stderr="gh: HTTP 502: Bad Gateway\n"),
            completed(0, stdout="data\n"),
        )
        self.assertEqual(outcome, "data\n")
        self.assertEqual(sub.call_count, 2)

    def test_persistent_transient_gh_failure_fails(self):
        """A gh command that keeps failing with a transient error fails after the retries."""
        failure = completed(1, stderr="You have exceeded a secondary rate limit.\n")
        outcome, sub = self.run_with(["gh", "api"], failure, failure, failure)
        self.assertIsInstance(outcome, pr_status.CommandError)
        self.assertEqual(sub.call_count, 3)

    def test_gh_failures_that_are_retried(self):
        """A gh command that fails with any of several transient errors is run again."""
        for message in [
            "error connecting to api.github.com\ncheck your internet connection",
            "HTTP 500: Internal Server Error",
            "dial tcp 140.82.112.6:443: connect: connection refused",
            "Could not resolve host: api.github.com",
            "Post https://api.github.com/graphql: net/http: TLS handshake timeout",
            "GraphQL: Something went wrong while executing your query.",
            "invalid character '<' looking for beginning of value",
        ]:
            with self.subTest(message=message):
                outcome, sub = self.run_with(
                    ["gh", "api"], completed(1, stderr=message + "\n"), completed(0, stdout="x")
                )
                self.assertEqual(outcome, "x")
                self.assertEqual(sub.call_count, 2)

    def test_retry_after_rate_limit_waits_a_minute(self):
        """Each retry after a rate limit waits at least GH_RATE_LIMIT_DELAY seconds."""
        failure = completed(1, stderr="You have exceeded a secondary rate limit.\n")
        self.run_with(["gh", "api"], failure, failure, completed(0))
        self.assertEqual(
            [call.args[0] for call in self.sleep.call_args_list],
            [pr_status.GH_RATE_LIMIT_DELAY, max(pr_status.GH_RETRY_DELAYS[1], 60)],
        )

    def test_retry_after_other_failure_waits_briefly(self):
        """The first retry after a transient failure other than a rate limit waits briefly."""
        failure = completed(1, stderr="HTTP 502: Bad Gateway\n")
        self.run_with(["gh", "api"], failure, completed(0))
        self.sleep.assert_called_once_with(pr_status.GH_RETRY_DELAYS[0])

    def test_gh_is_not_retried_after_retries_are_exhausted(self):
        """After a gh command fails even after every retry, later gh commands are not retried."""
        failure = completed(1, stderr="HTTP 503: Service Unavailable\n")
        self.run_with(["gh", "api"], failure, failure, failure)
        self.assertTrue(self.exhausted)
        outcome, sub = self.run_with(["gh", "pr", "view", "1"], failure)
        self.assertIsInstance(outcome, pr_status.CommandError)
        self.assertEqual(sub.call_count, 1)
        self.sleep.assert_not_called()

    def test_error_message_abbreviates_long_arguments(self):
        """The message of a failed command is one line, even if an argument spans lines."""
        query = "query={ viewer {\n" + "x" * 1000 + "\n} }"
        outcome, _ = self.run_with(
            ["gh", "api", "graphql", "-f", query], completed(1, stderr="HTTP 401: Bad\n")
        )
        message = str(outcome)
        self.assertNotIn("\n", message)
        self.assertNotIn("xxx", message)
        self.assertIn("gh api graphql -f 'query={ viewer {...' failed: HTTP 401: Bad", message)

    def test_retry_notice_abbreviates_long_arguments(self):
        """The notice of a retry is one line, even if an argument spans lines."""
        failure = completed(1, stderr="HTTP 502: Bad Gateway\n")
        self.run_with(
            ["gh", "api", "graphql", "-f", "query={\n" + "x" * 1000], failure, completed(0)
        )
        self.assertEqual(
            self.written(),
            "pr-status: gh api graphql -f 'query={...' failed: HTTP 502: Bad Gateway;"
            f" retrying in {pr_status.GH_RETRY_DELAYS[0]} seconds\n",
        )

    def test_query_pr_states_retries_transient_failure(self):
        """query_pr_states runs its query again after a transient failure."""
        data = '{"data": {"r0": {"pullRequest": {"state": "MERGED"}}}}'
        with (
            mock.patch.object(
                pr_status.subprocess,
                "run",
                side_effect=[completed(1, stderr="HTTP 502: Bad Gateway\n"), completed(0, data)],
            ) as sub,
            mock.patch.object(pr_status, "time"),
            mock.patch.object(pr_status, "GH_RETRIES_EXHAUSTED", False),
            mock.patch("sys.stderr"),
        ):
            states = pr_status.query_pr_states(["o/r#1"])
        self.assertEqual(states, {"o/r#1": "landed"})
        self.assertEqual(sub.call_count, 2)

    def test_query_pr_states_warns_of_failure(self):
        """query_pr_states warns if GitHub cannot be asked."""
        failure = completed(1, stderr="HTTP 401: Bad credentials\n")
        with (
            mock.patch.object(pr_status.subprocess, "run", return_value=failure),
            mock.patch.object(pr_status, "GH_RETRIES_EXHAUSTED", False),
            mock.patch("sys.stderr") as stderr,
        ):
            states = pr_status.query_pr_states(["o/r#1"])
        self.assertEqual(states, {})
        written = "".join(call.args[0] for call in stderr.write.call_args_list)
        self.assertIn("cannot read the states of the PRs", written)
        self.assertIn("HTTP 401: Bad credentials", written)

    def test_state_of_unreadable_pr_warns(self):
        """Repo.state_of warns about a PR whose state GitHub cannot report."""
        repo = config_repo()

        def failing_run(cmd):
            raise pr_status.CommandError(1, cmd, "", "HTTP 502: Bad Gateway\n")

        with (
            mock.patch.object(pr_status, "run", failing_run),
            mock.patch("sys.stderr", new_callable=io.StringIO) as err,
        ):
            self.assertIsNone(repo.state_of(12))
        self.assertIn("cannot read the state of Owner/Repo#12", err.getvalue())
        self.assertIn("HTTP 502: Bad Gateway", err.getvalue())

    def test_state_of_issue_is_silent(self):
        """Repo.state_of returns None, with no warning, for a number that is not a PR."""
        repo = config_repo()

        def failing_run(cmd):
            raise pr_status.CommandError(
                1, cmd, "", "GraphQL: Could not resolve to a PullRequest with the number of 12."
            )

        with (
            mock.patch.object(pr_status, "run", failing_run),
            mock.patch("sys.stderr", new_callable=io.StringIO) as err,
        ):
            self.assertIsNone(repo.state_of(12))
        self.assertEqual(err.getvalue(), "")

    def test_state_of_landed_pr(self):
        """Repo.state_of reports a landed PR."""
        repo = config_repo()
        with mock.patch.object(pr_status, "run", return_value='{"state": "MERGED"}'):
            self.assertEqual(repo.state_of(12), "landed")

    def test_query_pr_states_omits_unreadable_repository(self):
        """query_pr_states omits a PR whose repository GitHub cannot read."""
        data = json.dumps(
            {
                "data": {"r0": None, "r1": {"pullRequest": None}},
                "errors": [{"type": "NOT_FOUND", "path": ["r0"]}],
            }
        )
        with (
            mock.patch.object(pr_status.subprocess, "run", return_value=completed(1, data)),
            mock.patch.object(pr_status, "GH_RETRIES_EXHAUSTED", False),
        ):
            states = pr_status.query_pr_states(["a/private#1", "o/r#2"])
        self.assertEqual(states, {"o/r#2": None})

    def test_other_command_is_not_retried(self):
        """A command other than gh is not run again, whatever its error."""
        outcome, sub = self.run_with(
            ["git", "fetch"], completed(1, stderr="Connection timed out\n")
        )
        self.assertIsInstance(outcome, pr_status.CommandError)
        self.assertEqual(sub.call_count, 1)


class ApplyDescriptionUpdatesTest(unittest.TestCase):
    """Tests for apply_description_updates."""

    def test_failed_update_does_not_change_local_description(self):
        """A rejected GitHub update is returned and leaves the fetched body intact."""
        repo = types.SimpleNamespace(
            gh="owner/repo", prs={1: {"body": "old"}}, ref=lambda n: f"#{n}"
        )
        model = types.SimpleNamespace(repo=repo)
        error = pr_status.subprocess.CalledProcessError(1, ["gh"], stderr="denied")
        with (
            mock.patch.object(pr_status, "run", side_effect=error),
            mock.patch.object(pr_status, "refresh_description_facts") as refresh,
        ):
            update = pr_status.DescriptionUpdate(model, 1, "new")
            failures = pr_status.apply_description_updates([update], {})
        self.assertEqual(failures, [pr_status.FailedDescriptionUpdate(model, 1, error)])
        self.assertEqual(repo.prs[1]["body"], "old")
        refresh.assert_not_called()


class ChainConflictPrsTest(unittest.TestCase):
    """Tests for chain_conflict_prs."""

    @staticmethod
    def chain(*prs, from_upstream=True):
        """Return an UpdateChain of the given PRs.

        Returns:
            The UpdateChain.
        """
        return pr_status.UpdateChain(list(prs), from_upstream)

    def test_clean_chain(self):
        """A chain with no reported conflict is clean."""
        repo = types.SimpleNamespace(master_conflicts={}, pair_conflicts={})
        self.assertEqual(pr_status.chain_conflict_prs(repo, self.chain(1, 2, 3), True), set())

    def test_master_conflict_anywhere_in_chain(self):
        """An upstream conflict in a later PR affects the merge that reaches that PR."""
        repo = types.SimpleNamespace(master_conflicts={2: ["file"]}, pair_conflicts={})
        self.assertEqual(pr_status.chain_conflict_prs(repo, self.chain(1, 2, 3), True), {2})
        self.assertEqual(
            pr_status.chain_conflict_prs(repo, self.chain(1, 2, 3, from_upstream=False), True),
            {2},
        )
        self.assertEqual(
            pr_status.chain_conflict_prs(repo, self.chain(1, 2, 3, from_upstream=False), False),
            set(),
        )

    def test_master_conflict_of_first_pr_without_upstream(self):
        """A chain that does not start with upstream does not merge into its first PR."""
        repo = types.SimpleNamespace(master_conflicts={1: ["file"]}, pair_conflicts={})
        self.assertEqual(pr_status.chain_conflict_prs(repo, self.chain(1, 2, 3), True), {1})
        self.assertEqual(
            pr_status.chain_conflict_prs(repo, self.chain(1, 2, 3, from_upstream=False), True),
            set(),
        )

    def test_nonadjacent_pr_conflict(self):
        """A later merge receives earlier, nonadjacent PRs in the chain, through those between."""
        repo = types.SimpleNamespace(master_conflicts={}, pair_conflicts={(1, 3): ["file"]})
        self.assertEqual(
            pr_status.chain_conflict_prs(repo, self.chain(1, 2, 3, 4), True), {1, 2, 3}
        )


def transitive_closure(direct):
    """Return the transitive closure of the given graph.

    Args:
        direct: a graph, as a map from each PR's number to the numbers of the PRs that it
            depends on directly.

    Returns:
        A map from each PR's number to the numbers of the PRs that it depends on, directly
        or transitively.
    """
    result = {}
    for n in direct:
        reached = set()
        pending = list(direct[n])
        while pending:
            d = pending.pop()
            if d not in reached:
                reached.add(d)
                pending += direct[d]
        result[n] = reached
    return result


def dormant_model(
    direct, master_conflicts, dormant=(), cycle_affected=(), deleted_heads=(), all_deps=None
):
    """Return a stand-in for a Model, whose attributes about dormant PRs Model computes.

    Args:
        direct: the direct prerequisites of each PR in the update graph, as a map from its
            number to theirs
        master_conflicts: the files in which each PR conflicts with upstream, as a map from
            its number to a list of files
        dormant: the numbers of the dormant PRs
        cycle_affected: the numbers of the PRs that are in or after a cycle of the update
            graph
        deleted_heads: the numbers of the PRs whose head repository has been deleted
        all_deps: the transitive prerequisites of some PRs in the update graph, as a map from
            each one's number to theirs, which replace those of the transitive closure of
            direct

    Returns:
        The stand-in.
    """
    repo = types.SimpleNamespace(
        gh="owner/repo",
        default_branch="master",
        prs={n: {"owner": "" if n in deleted_heads else "owner"} for n in direct},
        master_conflicts=master_conflicts,
        pair_conflicts={},
        dormant=set(dormant),
    )
    model = types.SimpleNamespace(
        repo=repo,
        open=set(direct),
        update_direct=direct,
        update_all_deps=transitive_closure(direct) | (all_deps or {}),
        update_levels=pr_status.Model.graph_levels(direct),
        update_cycle_affected=set(cycle_affected),
    )
    model.chain_candidates = lambda: pr_status.Model.chain_candidates(model)
    model.dormant_omitted = pr_status.Model.dormant_omitted.func(model)
    model.dormant_conflicting = pr_status.Model.dormant_conflicting.func(model)
    return model


class PushChainsTest(unittest.TestCase):
    """Tests for push_chains."""

    @staticmethod
    def chains(direct, master_conflicts, has_upstream=True, conflicts_only=False, **kwargs):
        """Run push_chains on PRs whose direct prerequisites in the update graph are direct.

        Each PR n has the working copy "pr<n>".  The keyword arguments are those of
        dormant_model.

        Returns:
            The chains.
        """
        model = dormant_model(direct, master_conflicts, **kwargs)
        repo = model.repo
        upstream = {"master": pr_status.GitEntry("owner", "repo", "master")} if has_upstream else {}
        # pr_directories receives the PR's data, so look up the PR's number by identity.
        ids = {id(repo.prs[n]): n for n in direct}
        with (
            mock.patch.object(pr_status, "git_entries", return_value=upstream),
            mock.patch.object(
                pr_status, "pr_directories", lambda _r, pr, _base: [f"pr{ids[id(pr)]}"]
            ),
        ):
            return pr_status.push_chains(model, "/base", conflicts_only).chains

    def test_single_pr_chain(self):
        """A PR with no prerequisite or dependent forms a chain with upstream."""
        chains = self.chains({1: set(), 2: set(), 3: {2}}, {})
        self.assertEqual(chains, [["master", "pr2", "pr3"], ["master", "pr1"]])

    def test_single_pr_chain_conflicts_only(self):
        """A single-PR chain is retained exactly when its PR conflicts with upstream."""
        chains = self.chains({1: set(), 2: set(), 3: {2}}, {1: ["file"]}, conflicts_only=True)
        self.assertEqual(chains, [["master", "pr1"]])

    def test_no_single_pr_chain_without_upstream(self):
        """Without upstream, a single PR has nothing to push into it."""
        chains = self.chains({1: set(), 2: set(), 3: {2}}, {}, has_upstream=False)
        self.assertEqual(chains, [["pr2", "pr3"]])

    def test_upstream_only_at_roots(self):
        """A chain starts with upstream only if its first PR has no prerequisite.

        PR 2's branch receives upstream through PR 1's branch, not directly as well.
        """
        chains = self.chains({1: set(), 2: {1}, 3: {2}, 4: {2}}, {})
        self.assertEqual(chains, [["master", "pr1", "pr2", "pr3"], ["pr2", "pr4"]])

    def test_root_with_larger_number(self):
        """A chain that pushes from a PR's branch follows the chain that updates it.

        The root PR's number is larger than those of its dependents, so only the PRs'
        levels, not their numbers, order the chains.
        """
        chains = self.chains({5: set(), 2: {5}, 3: {2}, 4: {2}}, {})
        self.assertEqual(chains, [["master", "pr5", "pr2", "pr3"], ["pr2", "pr4"]])

    def test_upstream_only_at_roots_without_upstream(self):
        """Without upstream, no chain starts with it."""
        chains = self.chains({1: set(), 2: {1}, 3: {2}, 4: {2}}, {}, has_upstream=False)
        self.assertEqual(chains, [["pr1", "pr2", "pr3"], ["pr2", "pr4"]])

    def test_conflicts_only_retains_chain_that_updates_first_pr(self):
        """A retained chain needs the chains that update the branch that it starts with.

        Through that branch, the chain's other PRs' branches receive upstream.
        """
        chains = self.chains({1: set(), 2: {1}, 3: {2}, 4: {2}}, {4: ["file"]}, conflicts_only=True)
        self.assertEqual(chains, [["master", "pr1", "pr2", "pr3"], ["pr2", "pr4"]])

    def test_conflicts_only_omits_chain_that_only_pushes_from_conflicting_pr(self):
        """A chain that does not start with upstream does not merge upstream into its first PR."""
        chains = self.chains({1: set(), 2: {1}, 3: {2}, 4: {2}}, {2: ["file"]}, conflicts_only=True)
        self.assertEqual(chains, [["master", "pr1", "pr2", "pr3"]])

    def test_conflicts_only_omits_dormant_pr(self):
        """The chains with conflicts omit a dormant PR; the other chains keep it."""
        chains = self.chains({1: set(), 2: set()}, {1: ["file"], 2: ["file"]}, dormant={1})
        self.assertEqual(chains, [["master", "pr1"], ["master", "pr2"]])
        chains = self.chains(
            {1: set(), 2: set()}, {1: ["file"], 2: ["file"]}, conflicts_only=True, dormant={1}
        )
        self.assertEqual(chains, [["master", "pr2"]])

    def test_conflicts_only_omits_dormant_pr_and_dormant_dependents(self):
        """A dormant PR whose dependents are all dormant is omitted with them."""
        chains = self.chains(
            {1: set(), 2: {1}, 3: set()},
            {1: ["file"], 3: ["file"]},
            conflicts_only=True,
            dormant={1, 2},
        )
        self.assertEqual(chains, [["master", "pr3"]])

    def test_conflicts_only_keeps_dormant_pr_with_newer_dependent(self):
        """A dormant PR that a PR that is not dormant builds on stays in the chains."""
        chains = self.chains({1: set(), 2: {1}}, {1: ["file"]}, conflicts_only=True, dormant={1})
        self.assertEqual(chains, [["master", "pr1", "pr2"]])

    def test_conflicts_only_omits_dormant_pr_whose_dependents_are_in_no_chain(self):
        """A dependent in or after a cycle, or with a deleted head, keeps no dormant PR."""
        for kwargs in ({"cycle_affected": {2}}, {"deleted_heads": {2}}):
            with self.subTest(**kwargs):
                chains = self.chains(
                    {1: set(), 2: {1}}, {1: ["file"]}, conflicts_only=True, dormant={1}, **kwargs
                )
                self.assertEqual(chains, [])

    def test_conflicts_only_keeps_dormant_pr_with_transitive_newer_dependent(self):
        """A dormant PR that a PR that is not dormant builds on transitively stays."""
        # PR 3's branch contains PR 1's commits through PR 2's, so the update graph lacks
        # the edge from PR 2 to PR 1.
        chains = self.chains(
            {1: set(), 2: set(), 3: {2}},
            {1: ["file"]},
            conflicts_only=True,
            dormant={1, 2},
            all_deps={3: {1, 2}},
        )
        self.assertEqual(chains, [["master", "pr1"]])

    def test_no_chain_touches_cycle(self):
        """No chain pushes into or out of a PR in or after a cycle."""
        chains = self.chains(
            {1: set(), 2: {1, 3}, 3: {2}, 4: {3}, 5: {1}}, {}, cycle_affected={2, 3, 4}
        )
        self.assertEqual(chains, [["master", "pr1", "pr5"]])


class NewSnapshotTest(unittest.TestCase):
    """Tests for new_snapshot."""

    def test_round_trip(self):
        """The chains with conflicts of every repository, in order, survive a JSON round trip."""
        conflicting = [
            pr_status.PushChains(
                [["a", "a-branch-x"]],
                [],
                True,
                [pr_status.MissingBranch("a", "owner:master")],
                [],
            ),
            pr_status.PushChains([], [1], True, [], []),
            pr_status.PushChains(
                [["b", "b-branch y"], ["b", "b-branch-z"]],
                [],
                True,
                [pr_status.MissingBranch("b dir", "mernst:fix")],
                [],
            ),
        ]
        unblocked = [dict.fromkeys(pr_status.UNBLOCKED_PR_KEYS)]
        blocked = [{"url": "u", "author": "a", "ci": "failed", "prerequisites": ["v"]}]
        snapshot = json.loads(
            json.dumps(
                pr_status.new_snapshot(
                    "now",
                    "then",
                    {"repo": {}},
                    conflicting,
                    unblocked,
                    blocked,
                    ["bottleneck", "a#1"],
                )
            )
        )
        self.assertEqual(
            (snapshot["time"], snapshot["facts_time"], snapshot["facts"]),
            ("now", "then", {"repo": {}}),
        )
        self.assertEqual(pr_status.baseline(snapshot), ("then", {"repo": {}}))
        self.assertEqual(json.loads("\n".join(pr_status.format_unblocked_prs(snapshot))), unblocked)
        self.assertEqual(json.loads("\n".join(pr_status.format_blocked_prs(snapshot))), blocked)
        self.assertEqual(
            pr_status.format_push_chains(snapshot),
            ["a\ta-branch-x", "b\tb-branch y", "b\tb-branch-z"],
        )
        self.assertEqual(
            pr_status.format_missing_branches(snapshot), ["a\towner:master", "b dir\tmernst:fix"]
        )
        self.assertEqual(pr_status.previous_highlight(snapshot, None), ["bottleneck", "a#1"])


class BaselineTest(unittest.TestCase):
    """Tests for baseline."""

    def test_no_snapshot(self):
        """Without a snapshot, there are no facts to compare with."""
        self.assertEqual(pr_status.baseline(None), (None, {}))

    def test_old_snapshot(self):
        """A snapshot without "facts_time" records the facts of the run that wrote it."""
        self.assertEqual(
            pr_status.baseline({"time": "then", "facts": {"repo": {}}}), ("then", {"repo": {}})
        )


class ChangeReportTest(unittest.TestCase):
    """Tests that a run of pr-status reports the changes since the previous report."""

    OLD_FACTS: ClassVar[dict[str, Any]] = {
        "repo": {"prs": {}, "direct": {}, "master_conflicts": {}, "unblocked": [1]}
    }
    NEW_FACTS: ClassVar[dict[str, Any]] = {
        "repo": {"prs": {}, "direct": {}, "master_conflicts": {}, "unblocked": [2]}
    }

    def run_main(self, d, *options, order=(), exit_status=None):
        """Run pr-status in the given directory, where its facts are NEW_FACTS.

        load_models loads no repository, so the config orders no repository unless order
        names one, which load_models then omits.  The config gives a repository named NAME
        the GitHub slug "Org/NAME" and the prefix "NAME#".

        Args:
            d: a directory that holds no working copy directory.
            options: the command-line options of pr-status, such as "--no-change-report".
                Unless they include "--check", pr-status also gets "--no-documents".
            order: the config's "order":  the repositories that load_models omits.
            exit_status: the status, such as 1, with which pr-status must exit, or None if
                pr-status must return normally.

        Returns:
            What pr-status printed to standard output, and the snapshot that it wrote, as a
            dict parsed from the JSON of .pr-status-snapshot.json.
        """
        cfg = {
            "documents": {"dependencies": "pr-status.md"},
            "order": list(order),
            "repos": {name: {"gh": f"Org/{name}", "prefix": f"{name}#"} for name in order},
        }

        no_documents = [] if "--check" in options else ["--no-documents"]

        def report_changes(_models, old, new, *, show_landed):
            return [
                f"unblocked: {old['repo']['unblocked']} -> {new['repo']['unblocked']}",
                f"show_landed: {show_landed}",
            ]

        with (
            mock.patch.object(sys, "argv", ["pr-status", "-C", d, *no_documents, *options]),
            mock.patch.object(pr_status, "load_config", return_value=cfg),
            mock.patch.object(pr_status, "load_models", return_value=[]),
            mock.patch.object(pr_status, "facts", return_value=self.NEW_FACTS),
            mock.patch.object(pr_status, "report_changes", side_effect=report_changes),
            mock.patch.object(pr_status, "HIGHLIGHTED", set()),
            mock.patch("sys.stdout", new_callable=io.StringIO) as stdout,
        ):
            cwd = Path.cwd()
            try:
                if exit_status is None:
                    pr_status.main()
                else:
                    with self.assertRaises(SystemExit) as cm:
                        pr_status.main()
                    self.assertEqual(cm.exception.code, exit_status)
            finally:
                os.chdir(cwd)
        snapshot = json.loads((Path(d) / pr_status_config.SNAPSHOT).read_text())
        return stdout.getvalue(), snapshot

    def test_report(self):
        """A run without --no-change-report reports the changes, and records its facts."""
        with tempfile.TemporaryDirectory() as d:
            old = {"time": "t1", "facts_time": "t0", "facts": self.OLD_FACTS}
            (Path(d) / pr_status_config.SNAPSHOT).write_text(json.dumps(old))
            output, snapshot = self.run_main(d)
        self.assertIn("## Changes since the previous report of changes (t0)", output)
        self.assertIn("unblocked: [1] -> [2]", output)
        self.assertEqual(snapshot["facts"], self.NEW_FACTS)
        self.assertEqual(snapshot["facts_time"], snapshot["time"])
        self.assertNotEqual(snapshot["time"], "t1")

    def test_show_landed(self):
        """The report includes the landed PRs only if --show-landed is given."""
        for options, expected in [([], False), (["--show-landed"], True)]:
            with self.subTest(options=options), tempfile.TemporaryDirectory() as d:
                old = {"time": "t1", "facts_time": "t0", "facts": self.OLD_FACTS}
                (Path(d) / pr_status_config.SNAPSHOT).write_text(json.dumps(old))
                output, _ = self.run_main(d, *options)
                self.assertIn(f"show_landed: {expected}", output)

    def test_no_change_report(self):
        """A run with --no-change-report keeps the facts, for the next run to report."""
        with tempfile.TemporaryDirectory() as d:
            old = {"time": "t1", "facts_time": "t0", "facts": self.OLD_FACTS}
            (Path(d) / pr_status_config.SNAPSHOT).write_text(json.dumps(old))
            output, snapshot = self.run_main(d, "--no-change-report")
            self.assertNotIn("Changes since", output)
            self.assertEqual((snapshot["facts_time"], snapshot["facts"]), ("t0", self.OLD_FACTS))
            self.assertNotEqual(snapshot["time"], "t1")
            output, snapshot = self.run_main(d)
        self.assertIn("## Changes since the previous report of changes (t0)", output)
        self.assertIn("unblocked: [1] -> [2]", output)

    def test_omitted_repository(self):
        """A repository that load_models omits keeps its recorded facts, and the status is 1.

        The snapshot is written anyway.
        """
        with tempfile.TemporaryDirectory() as d:
            gone = {"prs": {}, "direct": {}, "master_conflicts": {}, "unblocked": [3]}
            old = {"time": "t1", "facts_time": "t0", "facts": {**self.OLD_FACTS, "gone": gone}}
            (Path(d) / pr_status_config.SNAPSHOT).write_text(json.dumps(old))
            _, snapshot = self.run_main(d, order=["gone"], exit_status=1)
            self.assertEqual(snapshot["facts"], {**self.NEW_FACTS, "gone": gone})

    def test_omitted_repository_highlight(self):
        """A highlight of a PR of an omitted repository selects nothing, but is recorded."""
        with tempfile.TemporaryDirectory() as d:
            old = {"time": "t1", "facts_time": "t0", "facts": self.OLD_FACTS}
            (Path(d) / pr_status_config.SNAPSHOT).write_text(json.dumps(old))
            _, snapshot = self.run_main(d, "--highlight", "gone#3", order=["gone"], exit_status=1)
        self.assertEqual(snapshot["highlight"], ["gone#3"])

    def test_omitted_repository_check(self):
        """With --check, a repository that load_models omits makes the status 1."""
        with tempfile.TemporaryDirectory() as d:
            old = {"time": "t1", "facts_time": "t0", "facts": self.OLD_FACTS}
            (Path(d) / pr_status_config.SNAPSHOT).write_text(json.dumps(old))
            _, snapshot = self.run_main(d, "--check", order=["gone"], exit_status=1)
        self.assertEqual(snapshot, old)

    def test_no_change_report_without_snapshot(self):
        """Without a snapshot, a run with --no-change-report records no facts."""
        with tempfile.TemporaryDirectory() as d:
            _, snapshot = self.run_main(d, "--no-change-report")
        self.assertEqual((snapshot["facts_time"], snapshot["facts"]), (None, {}))

    def test_not_with_printing(self):
        """--no-change-report is not allowed with an option that prints the snapshot."""
        result = subprocess.run(
            [
                sys.executable,
                str(TOPLEVEL / "pr-status"),
                "--no-change-report",
                "--print-unblocked-prs",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("--no-change-report is not allowed with --print-unblocked-prs", result.stderr)


class ReportChangesTest(unittest.TestCase):
    """Tests for report_changes."""

    def test_master_conflicts(self):
        """A change in conflicts with the default branch is reported as numbers of files."""
        repo = types.SimpleNamespace(name="repo", ref=lambda k: f"#{k}")
        model = types.SimpleNamespace(repo=repo, open={1, 2, 3, 4, 5})
        old = {
            "repo": {
                "prs": {},
                "direct": {},
                "master_conflicts": {
                    "1": ["a", "b"],
                    "3": ["c"],
                    "4": ["a", "b"],
                    "5": ["e", "f"],
                    "6": ["g"],
                },
                "unblocked": [],
            }
        }
        new = {
            "repo": {
                "prs": {},
                "direct": {},
                "master_conflicts": {"1": ["a", "b", "c"], "2": ["d"], "3": ["c"], "4": ["a", "c"]},
                "unblocked": [],
            }
        }
        # #4 conflicts in as many files as before, and #6 is no longer open.
        self.assertEqual(
            pr_status.report_changes([model], old, new, show_landed=False),
            [
                "master conflicts: #1: 2 -> 3 files",
                "master conflicts: #2: 0 -> 1 files",
                "master conflicts: #5: 2 -> 0 files",
            ],
        )

    def test_landed(self):
        """A landed PR is reported only if show_landed; a closed PR is always reported."""
        states = {1: "landed", 2: "closed"}
        repo = types.SimpleNamespace(
            name="repo",
            ref=lambda k: f"#{k}",
            refs=lambda ks: ", ".join(f"#{k}" for k in ks),
            state_of=states.get,
        )
        model = types.SimpleNamespace(repo=repo, open=set())
        empty = {"prs": {}, "direct": {}, "master_conflicts": {}, "unblocked": []}
        prs = {"1": {"title": "One"}, "2": {"title": "Two"}}
        old = {"repo": {**empty, "prs": prs, "unblocked": [1, 2]}}
        new = {"repo": empty}
        others = ["closed: #2 Two", "no longer unblocked (gone): #2"]
        self.assertEqual(pr_status.report_changes([model], old, new, show_landed=False), others)
        self.assertEqual(
            pr_status.report_changes([model], old, new, show_landed=True),
            ["landed: #1 One", *others],
        )


class FormatPushChainsTest(unittest.TestCase):
    """Tests for format_push_chains."""

    def test_one_line_per_chain(self):
        """Each chain is one line, with its directories separated by tabs."""
        snapshot = {"conflicting_push_chains": [["a", "a-branch-x", "a-branch y"], ["b", "c"]]}
        self.assertEqual(
            pr_status.format_push_chains(snapshot), ["a\ta-branch-x\ta-branch y", "b\tc"]
        )

    def test_no_chains(self):
        """A snapshot that records no chain with conflicts yields no line."""
        self.assertEqual(pr_status.format_push_chains({"conflicting_push_chains": []}), [])

    def test_missing_key(self):
        """A snapshot that does not record the chains is an error."""
        with self.assertRaisesRegex(ValueError, "does not record the dependency chains"):
            pr_status.format_push_chains({"time": "now", "facts": {}})

    def test_tab_or_newline(self):
        """A directory whose name contains a tab or newline is an error."""
        for d in ("a\tb", "a\nb"):
            with self.subTest(d=d), self.assertRaisesRegex(ValueError, "tab or newline"):
                pr_status.format_push_chains({"conflicting_push_chains": [["a", d]]})


class MissingBranchesTest(unittest.TestCase):
    """Tests for the missing branches that push_chains computes."""

    @staticmethod
    def missing(
        master_conflicts,
        update_direct=None,
        pair_conflicts=(),
        has_dir=(),
        has_upstream=False,
        deleted_heads=(),
        cycle_affected=(),
        entries=None,
        clone="repo",
    ):
        """Return the missing branches that push_chains computes, for open PRs 1 through 5.

        PR n's branch is "branch<n>" of the fork of "MErnst".

        Args:
            master_conflicts: a map from the number of each PR that conflicts with upstream
                to its conflicting files
            update_direct: a map from a PR's number to the numbers of the PRs that its branch
                is updated from, for the PRs that have any
            pair_conflicts: the pairs of the numbers of PRs whose branches conflict
            has_dir: the numbers of the PRs that have a working copy
            has_upstream: True if the clone "repo" has the default branch checked out
            deleted_heads: the numbers of the PRs whose head repository has been deleted
            cycle_affected: the numbers of the PRs that are in or after a cycle of the
                update graph
            entries: the git clones of the directory that holds the working copy directories,
                as a map from each entry to its GitEntry, or None for just a clone "repo" of
                the repository
            clone: the repository's clone in the config

        Returns:
            The branches, as "DIRECTORY OWNER:BRANCH" strings.
        """
        update_direct = {n: set() for n in range(1, 6)} | (update_direct or {})
        prs = {
            n: {"owner": "" if n in deleted_heads else "MErnst", "headRefName": f"branch{n}"}
            for n in update_direct
        }
        repo = types.SimpleNamespace(
            gh="Owner/repo",
            owner="Owner",
            clone=clone,
            default_branch="master",
            prs=prs,
            master_conflicts=master_conflicts,
            pair_conflicts={(min(a, b), max(a, b)): ["file"] for a, b in pair_conflicts},
        )

        def level(n):
            """Return the level of PR n in the update graph, which has no cycle.

            Returns:
                1 if PR n has no prerequisite, or else 1 more than the greatest level of its
                prerequisites.
            """
            return 1 + max((level(d) for d in update_direct[n]), default=0)

        model = types.SimpleNamespace(
            repo=repo,
            open=set(prs),
            update_direct=update_direct,
            update_levels={n: level(n) for n in update_direct},
            update_cycle_affected=set(cycle_affected),
        )
        if entries is None:
            branch = "master" if has_upstream else "other"
            entries = {"repo": pr_status.GitEntry("owner", "repo", branch)}
        with (
            mock.patch.object(pr_status, "git_entries", return_value=entries),
            mock.patch.object(
                pr_status,
                "pr_directories",
                lambda _r, pr, _base: ["d"] if int(pr["headRefName"][6:]) in has_dir else [],
            ),
        ):
            missing = pr_status.push_chains(model, "/base").missing_branches
        return [f"{b.directory} {b.branch}" for b in missing]

    def test_master_conflict(self):
        """A conflict with upstream needs upstream and the PR's branch, with lowercase owners."""
        self.assertEqual(self.missing({2: ["file"]}), ["repo owner:master", "repo mernst:branch2"])

    def test_existing_working_copies(self):
        """A branch that has a working copy is not missing."""
        self.assertEqual(self.missing({2: ["file"]}, has_dir={2}), ["repo owner:master"])
        self.assertEqual(self.missing({2: ["file"]}, has_upstream=True), ["repo mernst:branch2"])

    def test_prerequisite_conflict(self):
        """A conflict with a prerequisite needs both PRs' branches, but not upstream."""
        self.assertEqual(self.missing({}, {4: {1}}, [(1, 4)], has_dir={4}), ["repo mernst:branch1"])

    def test_both_conflicts(self):
        """A PR that conflicts with a prerequisite and with upstream needs all 3 branches."""
        self.assertEqual(
            self.missing({4: ["file"]}, {4: {1}}, [(1, 4)]),
            ["repo owner:master", "repo mernst:branch1", "repo mernst:branch4"],
        )

    def test_no_duplicates(self):
        """A branch that several conflicts need appears once."""
        self.assertEqual(
            self.missing({}, {3: {1}, 4: {1}}, [(1, 3), (1, 4)], has_dir={3, 4}),
            ["repo mernst:branch1"],
        )

    def test_nonadjacent_conflict(self):
        """A conflict between nonadjacent PRs of a chain needs the PRs between them too."""
        self.assertEqual(
            self.missing({}, {2: {1}, 3: {2}}, [(1, 3)]),
            ["repo mernst:branch1", "repo mernst:branch2", "repo mernst:branch3"],
        )

    def test_only_conflicting_part_of_chain(self):
        """A PR of the chain that precedes every conflict is not needed."""
        self.assertEqual(
            self.missing({}, {2: {1}, 3: {2}}, [(2, 3)]),
            ["repo mernst:branch2", "repo mernst:branch3"],
        )

    def test_deleted_head(self):
        """A PR whose head repository has been deleted needs no branch, not even upstream."""
        self.assertEqual(self.missing({2: ["file"]}, deleted_heads={2}), [])

    def test_cycle_affected(self):
        """A PR in or after a cycle, which no chain contains, needs no branch."""
        self.assertEqual(self.missing({2: ["file"]}, cycle_affected={2}), [])
        self.assertEqual(self.missing({}, {4: {1}}, [(1, 4)], has_dir={1}, cycle_affected={4}), [])

    def test_fork_clone_only(self):
        """Without a clone of the repository itself, upstream cannot be checked out."""
        entries = {"repo-fork-mernst": pr_status.GitEntry("mernst", "repo", "other")}
        self.assertEqual(
            self.missing({2: ["file"]}, entries=entries, clone="repo-fork-mernst"),
            ["repo-fork-mernst mernst:branch2"],
        )

    def test_directory_in_base(self):
        """The directory is in base, preferably the clone in the config."""
        self.assertEqual(
            self.missing({2: ["file"]}, clone="/elsewhere/repo"),
            ["repo owner:master", "repo mernst:branch2"],
        )
        entries = {
            "a": pr_status.GitEntry("owner", "repo", "x"),
            "b": pr_status.GitEntry("owner", "repo", "y"),
            "other": pr_status.GitEntry("owner", "other", "z"),
        }
        self.assertEqual(
            self.missing({2: ["file"]}, entries=entries, clone="b"),
            ["b owner:master", "b mernst:branch2"],
        )
        self.assertEqual(self.missing({2: ["file"]}, entries={}), [])

    def test_no_conflict(self):
        """Without a conflict, no branch is missing."""
        self.assertEqual(self.missing({}, {2: {1}}), [])


class FormatMissingBranchesTest(unittest.TestCase):
    """Tests for format_missing_branches."""

    def test_missing_key(self):
        """A snapshot that does not record the branches is an error."""
        with self.assertRaisesRegex(ValueError, "does not record the branches"):
            pr_status.format_missing_branches({"time": "now", "facts": {}})

    def test_tab_or_newline(self):
        """A clone whose path contains a tab or newline is an error."""
        for d in ("a\tb", "a\nb"):
            with self.subTest(d=d), self.assertRaisesRegex(ValueError, "tab or newline"):
                pr_status.format_missing_branches({"missing_branches": [[d, "o:b"]]})


class UnblockedPrsTest(unittest.TestCase):
    """Tests for unblocked_prs."""

    @staticmethod
    def model(name, unblocked, reviews_and_ci, assignees=None):
        """Return a model of a repository.

        Args:
            name: a repository's key in the config's "repos", such as "daikon"
            unblocked: the numbers of the repository's unblocked PRs, such as [1, 2]
            reviews_and_ci: the CI results of the repository's PRs, as a ReviewsAndCi, or
                None if reading them is an error
            assignees: a map from a PR's number to the GitHub logins of its assignees, such
                as {1: ["bob", "alice"]}, or None if no PR has an assignee

        Returns:
            A model whose repository's GitHub slug is "org/NAME".
        """
        gh = f"org/{name}"
        assignees = assignees or {}

        class Repo:
            """A repository whose CI results are reviews_and_ci."""

            def __init__(self):
                self.name = name
                self.gh = gh
                self.prs = {
                    n: {
                        "number": n,
                        "author": {"login": f"user{n}"},
                        "assignees": [{"login": login} for login in assignees.get(n, [])],
                        "headRefOid": f"{n:040x}",
                    }
                    for n in unblocked
                }

            @staticmethod
            def url(n):
                return f"https://github.com/{gh}/pull/{n}"

            @property
            def reviews_and_ci(self):
                if reviews_and_ci is None:
                    msg = f"read the CI results of {gh}"
                    raise AssertionError(msg)
                return reviews_and_ci

        model = types.SimpleNamespace(repo=Repo(), unblocked=lambda: sorted(unblocked))
        model.assignees = lambda n: pr_status.Model.assignees(model, n)
        return model

    def test_prs(self):
        """Each unblocked PR is described, in the order of the repositories and then by number.

        The CI results of repository c, which has no unblocked PR, are not read.
        """
        models = [
            self.model(
                "a",
                [3, 1, 2, 4],
                pr_status.ReviewsAndCi({}, {1: [None]}, {2}, {4}, {}),
                {1: ["bob", "alice"], 3: ["carol"]},
            ),
            self.model("b", [5], pr_status.ReviewsAndCi({}, {}, set(), set(), {}, known=False)),
            self.model("c", [], None),
        ]
        directories = {1: ["a-branch-x", "a-branch-y"], 5: ["b-branch-z"]}
        with mock.patch.object(
            pr_status,
            "pr_directories",
            lambda _repo, pr, _base: directories.get(pr["number"], []),
        ):
            result = pr_status.unblocked_prs(models, "/base")
        self.assertEqual(
            result,
            [
                {
                    "repo": "a",
                    "gh": "org/a",
                    "number": 1,
                    "url": "https://github.com/org/a/pull/1",
                    "author": "user1",
                    "assignees": ["alice", "bob"],
                    "head": "0000000000000000000000000000000000000001",
                    "directories": ["a-branch-x", "a-branch-y"],
                    "ci": "failed",
                },
                {
                    "repo": "a",
                    "gh": "org/a",
                    "number": 2,
                    "url": "https://github.com/org/a/pull/2",
                    "author": "user2",
                    "assignees": [],
                    "head": "0000000000000000000000000000000000000002",
                    "directories": [],
                    "ci": "passed",
                },
                {
                    "repo": "a",
                    "gh": "org/a",
                    "number": 3,
                    "url": "https://github.com/org/a/pull/3",
                    "author": "user3",
                    "assignees": ["carol"],
                    "head": "0000000000000000000000000000000000000003",
                    "directories": [],
                    "ci": "pending",
                },
                {
                    "repo": "a",
                    "gh": "org/a",
                    "number": 4,
                    "url": "https://github.com/org/a/pull/4",
                    "author": "user4",
                    "assignees": [],
                    "head": "0000000000000000000000000000000000000004",
                    "directories": [],
                    "ci": "none",
                },
                {
                    "repo": "b",
                    "gh": "org/b",
                    "number": 5,
                    "url": "https://github.com/org/b/pull/5",
                    "author": "user5",
                    "assignees": [],
                    "head": "0000000000000000000000000000000000000005",
                    "directories": ["b-branch-z"],
                    "ci": "unknown",
                },
            ],
        )


class FormatUnblockedPrsTest(unittest.TestCase):
    """Tests for format_unblocked_prs."""

    def test_missing_key(self):
        """A snapshot that does not record the unblocked PRs is an error."""
        with self.assertRaisesRegex(ValueError, "does not record the unblocked PRs"):
            pr_status.format_unblocked_prs({"time": "now", "facts": {}})

    def test_no_prs(self):
        """A snapshot that records no unblocked PR yields an empty JSON array."""
        self.assertEqual(pr_status.format_unblocked_prs({"unblocked_prs": []}), ["[]"])

    def test_missing_pr_key(self):
        """A snapshot that omits a key of an unblocked PR is an error that names the key."""
        pr = dict.fromkeys(pr_status.UNBLOCKED_PR_KEYS - {"assignees"})
        with self.assertRaisesRegex(ValueError, 'does not record "assignees" for every'):
            pr_status.format_unblocked_prs({"unblocked_prs": [pr]})


class BlockedPrsTest(unittest.TestCase):
    """Tests for blocked_prs and format_blocked_prs."""

    def test_prs(self):
        """Each blocked PR is described, with its direct prerequisites or else all of them."""
        repo = types.SimpleNamespace(
            url=lambda n: f"https://github.com/org/a/pull/{n}",
            prs={n: {"author": {"login": f"user{n}"}} for n in (3, 4, 5)},
            reviews_and_ci=pr_status.ReviewsAndCi({}, {3: [None]}, {4}, set(), {}),
        )
        model = types.SimpleNamespace(
            repo=repo,
            blocked=lambda: [3, 4, 5],
            direct={3: {2, 1}, 4: set(), 5: set()},
            external={3: ["org/b#7"], 4: ["org/b#8"], 5: []},
            all_deps={3: {1, 2}, 4: set(), 5: {6}},
        )
        a = "https://github.com/org/a/pull/"
        b = "https://github.com/org/b/pull/"
        self.assertEqual(
            pr_status.blocked_prs([model]),
            [
                {
                    "url": f"{a}3",
                    "author": "user3",
                    "ci": "failed",
                    "prerequisites": [f"{a}1", f"{a}2", f"{b}7"],
                },
                {"url": f"{a}4", "author": "user4", "ci": "passed", "prerequisites": [f"{b}8"]},
                {"url": f"{a}5", "author": "user5", "ci": "pending", "prerequisites": [f"{a}6"]},
            ],
        )

    def test_missing_key(self):
        """A snapshot that does not record the blocked PRs is an error."""
        with self.assertRaisesRegex(ValueError, "does not record the blocked PRs"):
            pr_status.format_blocked_prs({"time": "now", "facts": {}})


class PreviousHighlightTest(unittest.TestCase):
    """Tests for previous_highlight."""

    HIGHLIGHTED_DOCUMENT = "As of 2026-11-05 17:59 PST, by `pr-status --highlight bottleneck`.\n"

    def test_no_snapshot(self):
        """Without a snapshot, there are no previous arguments."""
        self.assertEqual(pr_status.previous_highlight(None, self.HIGHLIGHTED_DOCUMENT), [])

    def test_missing_key(self):
        """A snapshot that does not record the arguments of a highlighting run is an error."""
        with self.assertRaisesRegex(ValueError, "does not record the arguments"):
            pr_status.previous_highlight({"time": "now", "facts": {}}, self.HIGHLIGHTED_DOCUMENT)

    def test_missing_key_without_highlights(self):
        """A snapshot without the arguments of a run that highlighted nothing yields []."""
        old = {"time": "now", "facts": {}}
        self.assertEqual(pr_status.previous_highlight(old, "As of 2026-11-05 17:59 PST.\n"), [])
        self.assertEqual(pr_status.previous_highlight(old, None), [])

    def test_recorded(self):
        """The recorded arguments are returned."""
        self.assertEqual(
            pr_status.previous_highlight({"highlight": ["bottleneck"]}, None), ["bottleneck"]
        )

    def test_malformed(self):
        """Recorded arguments that are not a list of strings are an error."""
        for value in (None, "bottleneck", [1], {"a": "b"}):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "list of strings"):
                pr_status.previous_highlight({"highlight": value}, None)


class PreviousArgumentsTest(unittest.TestCase):
    """Tests for `pr-status --previous-arguments`."""

    def run_in(self, d, snapshot_text, *options):
        """Run pr-status in the given directory, which holds the given snapshot.

        Args:
            d: a directory that holds no working copy directory.
            snapshot_text: the text of .pr-status-snapshot.json in d.
            options: the command-line options of pr-status, such as "--previous-arguments".

        Returns:
            The completed process.
        """
        (Path(d) / pr_status_config.SNAPSHOT).write_text(snapshot_text)
        return subprocess.run(
            [sys.executable, PrintConflictingPushChainsTest.PR_STATUS, "-C", d, *options],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_old_snapshot(self):
        """A snapshot that does not record the arguments of a highlighting run is an error.

        pr-status then writes no document, rather than one without the previous highlights.
        """
        with tempfile.TemporaryDirectory() as d:
            document = Path(d) / pr_status_config.DEFAULT_DEPENDENCY_DOCUMENT
            document.write_text(PreviousHighlightTest.HIGHLIGHTED_DOCUMENT)
            result = self.run_in(
                d, json.dumps({"time": "now", "facts": {}}), "--previous-arguments"
            )
            self.assertEqual(
                sorted(p.name for p in Path(d).iterdir()),
                sorted([pr_status_config.SNAPSHOT, document.name]),
            )
            self.assertEqual(document.read_text(), PreviousHighlightTest.HIGHLIGHTED_DOCUMENT)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("--previous-arguments: ", result.stderr)
        self.assertIn("does not record the arguments", result.stderr)

    def test_malformed_snapshot(self):
        """A snapshot that is not valid JSON yields an error message, not a traceback."""
        for options in ([], ["--previous-arguments"]):
            with self.subTest(options=options), tempfile.TemporaryDirectory() as d:
                result = self.run_in(d, '{"time": ', *options)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("Traceback", result.stderr)
                self.assertIn(
                    f"pr-status: cannot read {pr_status_config.SNAPSHOT}: ", result.stderr
                )


class PrintConflictingPushChainsTest(unittest.TestCase):
    """Tests for `pr-status --print-conflicting-push-chains`."""

    PR_STATUS = str(Path(__file__).resolve().parent.parent / "pr-status")

    def run_option(self, snapshot):
        """Run `pr-status --print-conflicting-push-chains` in a directory with a snapshot.

        Args:
            snapshot: the text of .pr-status-snapshot.json, or None to write no snapshot

        Returns:
            The completed process, with its output as text.
        """
        with tempfile.TemporaryDirectory() as d:
            if snapshot is not None:
                (Path(d) / pr_status_config.SNAPSHOT).write_text(snapshot)
            return subprocess.run(
                [sys.executable, self.PR_STATUS, "-C", d, "--print-conflicting-push-chains"],
                capture_output=True,
                text=True,
                check=False,
            )

    def test_prints_chains(self):
        """Only the chains are printed, one per line."""
        snapshot = pr_status.new_snapshot(
            "now",
            "now",
            {},
            [
                pr_status.PushChains(
                    [["a", "a-branch-x"], ["a", "a-branch y", "z"]], [], True, [], []
                )
            ],
            [],
            [],
            [],
        )
        result = self.run_option(json.dumps(snapshot))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "a\ta-branch-x\na\ta-branch y\tz\n")

    def test_no_snapshot(self):
        """Without a snapshot, the option fails, printing nothing to standard output."""
        result = self.run_option(None)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("--print-conflicting-push-chains", result.stderr)

    def test_prints_missing_branches(self):
        """`--print-missing-branches` prints only the branches, one per line."""
        snapshot = pr_status.new_snapshot(
            "now",
            "now",
            {},
            [pr_status.PushChains([], [], False, [pr_status.MissingBranch("a", "o:m")], [])],
            [],
            [],
            [],
        )
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / pr_status_config.SNAPSHOT).write_text(json.dumps(snapshot))
            result = subprocess.run(
                [sys.executable, self.PR_STATUS, "-C", d, "--print-missing-branches"],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "a\to:m\n")

    def test_prints_unblocked_prs(self):
        """`--print-unblocked-prs` prints only the unblocked PRs, as JSON."""
        unblocked = [
            {
                "repo": "a",
                "gh": "o/a",
                "number": 1,
                "url": "https://github.com/o/a/pull/1",
                "author": "octocat",
                "assignees": [],
                "head": "1" * 40,
                "directories": ["a-branch-x"],
                "ci": "passed",
            }
        ]
        snapshot = pr_status.new_snapshot("now", "now", {}, [], unblocked, [], [])
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / pr_status_config.SNAPSHOT).write_text(json.dumps(snapshot))
            result = subprocess.run(
                [sys.executable, self.PR_STATUS, "-C", d, "--print-unblocked-prs"],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), unblocked)


class ExclusiveOptionsTest(unittest.TestCase):
    """Tests that pr-status rejects options that choose different things to do."""

    PR_STATUS = PrintConflictingPushChainsTest.PR_STATUS

    def test_rejected(self):
        """Each combination fails with a usage error, before reading any file."""
        for options in [
            ["--check", "--print-conflicting-push-chains"],
            ["--check", "--no-documents"],
            ["--no-documents", "--print-unblocked-prs"],
            ["--print-document", "--print-conflicting-push-chains"],
            ["--print-config", "--print-document"],
            ["--print-land-after", "o/r", "--check"],
            ["--print-land-after", "o/r", "--highlight", "repo#1"],
            ["--print-conflicting-push-chains", "--highlight", "repo#1"],
            ["--print-conflicting-push-chains", "--print-missing-branches"],
            ["--print-missing-branches", "--highlight", "repo#1"],
            ["--print-unblocked-prs", "--print-missing-branches"],
            ["--print-unblocked-prs", "--highlight", "repo#1"],
            ["--previous-arguments", "--highlight", "repo#1"],
            ["--print-unblocked-prs", "--previous-arguments"],
            ["--print-document", "--previous-arguments"],
        ]:
            with self.subTest(options=options), tempfile.TemporaryDirectory() as d:
                result = subprocess.run(
                    [sys.executable, self.PR_STATUS, "-C", d, *options],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertIn("not allowed with", result.stderr)


class PrSectionsTest(unittest.TestCase):
    """Tests for gen_unblocked and gen_blocked."""

    @staticmethod
    def sections(unblocked, blocked, label="repo"):
        """Return the "unblocked-REPO" and "blocked-REPO" sections of the given repository.

        Args:
            unblocked: the numbers of a repository's unblocked PRs, such as [1, 2]
            blocked: the numbers of the repository's blocked PRs
            label: the repository's label, or None to omit it from the sections' headings

        Returns:
            The lines of the two sections, each with "TABLE" in place of its table.  The
            table's cells are mocks.
        """
        model = types.SimpleNamespace(
            open=set(unblocked) | set(blocked),
            unblocked=lambda: sorted(unblocked),
            blocked=lambda: sorted(blocked),
        )
        cells = dict.fromkeys(
            [
                "needed_by",
                "textual_conflicts",
                "dependency_cells",
            ],
            mock.DEFAULT,
        )
        with mock.patch.multiple(pr_status, pr_table=mock.Mock(return_value=["TABLE"]), **cells):
            return (
                pr_status.gen_unblocked(model, {}, "/base", label),
                pr_status.gen_blocked(model, {}, "/base", label),
            )

    def test_no_prs(self):
        """With no open PR, neither section has a heading or a table."""
        self.assertEqual(self.sections([], []), ([], []))

    def test_no_blocked_prs(self):
        """With no blocked PR, only the "Unblocked PRs" section has a heading and a table."""
        self.assertEqual(
            self.sections([1], []), (["", "## Unblocked PRs (repo)", "", "TABLE", ""], [])
        )

    def test_no_unblocked_prs(self):
        """With a blocked PR, the "Unblocked PRs" section has a heading, even if it has no PR."""
        self.assertEqual(
            self.sections([], [1]),
            (
                ["", "## Unblocked PRs (repo)", "", "None.", ""],
                ["", "## Blocked PRs (repo)", "", "TABLE", ""],
            ),
        )

    def test_no_label(self):
        """Without a label, the sections' headings name no repository."""
        self.assertEqual(
            self.sections([1], [2], label=None),
            (
                ["", "## Unblocked PRs", "", "TABLE", ""],
                ["", "## Blocked PRs", "", "TABLE", ""],
            ),
        )


class DependencyDocumentTest(unittest.TestCase):
    """Tests for dependency_document."""

    # The generators of the sections that are not per-repository.
    GENERATORS = (
        "gen_status",
        "gen_clusters",
        "gen_graph",
        "gen_updating_branches",
        "gen_directories",
    )
    # The generators of the per-repository sections, whose last argument is a label.
    REPO_GENERATORS = (
        "gen_unblocked",
        "gen_blocked",
        "gen_details",
        "gen_prerequisites",
        "gen_independent",
    )

    @staticmethod
    def section(generator, per_repository):
        """Return a mock of the given section generator.

        Args:
            generator: a section generator's name, such as "gen_status"
            per_repository: True if the generator's last argument is a repository's label

        Returns:
            A function that returns the section's lines:  a "## " heading that names the
            section, such as "## status", and the label (if any), set off by blank lines.
        """

        def generate(*args):
            heading = "## " + generator.removeprefix("gen_")
            if per_repository and args[-1] is not None:
                heading += f" ({args[-1]})"
            return ["", heading, ""]

        return generate

    def document(self, labels=("repo",), optional=None):
        """Return the dependency document, with each section replaced by its heading.

        Args:
            labels: the labels of the repositories, such as ["daikon", "fjalar"]
            optional: the config's "optional_sections", or None to omit it

        Returns:
            The text of the dependency document.
        """
        models = [types.SimpleNamespace(repo=types.SimpleNamespace(label=lbl)) for lbl in labels]
        docs = {} if optional is None else {"optional_sections": optional}
        gens = {g: self.section(g, False) for g in self.GENERATORS}
        gens |= {g: self.section(g, True) for g in self.REPO_GENERATORS}

        def push_commands(_models, chains, _base):
            return "conflicting" if chains == "CONFLICTING" else "all"

        def gen_push_commands(commands, _base, conflicts_only=False):
            return ["", f"### {commands} commands" + (" only" if conflicts_only else ""), ""]

        with mock.patch.multiple(
            pr_status,
            push_commands=push_commands,
            gen_push_commands=gen_push_commands,
            **gens,
        ):
            return pr_status.dependency_document(
                models, {"documents": docs}, "/base", "now", "src PR status", "ALL", "CONFLICTING"
            )

    def test_document(self):
        """The document has a header, then the sections, each set off by one blank line."""
        text = self.document()
        self.assertTrue(
            text.startswith(
                "---\ntitle: src PR status\n---\n\n# src PR status\n\n"
                "As of now.\nGenerated by `pr-status`; do not edit it by hand.\n\n"
                "## How dependencies are determined\n\nA PR depends on another PR if"
            ),
            text,
        )
        self.assertTrue(
            text.endswith(
                ' then the PR is a fix to the other PR, marked "(fix)".\n\n'
                "## status\n\n## clusters\n\n## updating_branches\n\n"
                "### conflicting commands only\n\n"
                "### all commands\n\n"
                "## unblocked\n\n## blocked\n\n## directories\n"
            ),
            text,
        )

    def test_no_optional_sections(self):
        """Without "optional_sections", no optional section is generated."""
        text = self.document()
        for name in ("graph", "details", "prerequisites", "independent"):
            with self.subTest(name=name):
                self.assertNotIn(f"## {name}", text)

    def test_optional_sections(self):
        """Each optional section that the config names is generated, in a fixed order."""
        text = self.document(labels=["a", "b"], optional=["independent", "graph", "details"])
        headings = [line for line in text.splitlines() if line.startswith("## ")][1:]
        self.assertEqual(
            headings,
            [
                "## status",
                "## clusters",
                "## graph",
                "## updating_branches",
                "## unblocked (a)",
                "## blocked (a)",
                "## details (a)",
                "## independent (a)",
                "## unblocked (b)",
                "## blocked (b)",
                "## details (b)",
                "## independent (b)",
                "## directories",
            ],
        )

    def test_one_repository_unlabeled(self):
        """With one repository, the per-repository sections' headings name no repository."""
        self.assertIn("## unblocked\n", self.document(optional=["prerequisites"]))
        self.assertIn("## prerequisites\n", self.document(optional=["prerequisites"]))

    def test_quotes_title(self):
        """A title that YAML would misread is quoted in the front matter."""
        with mock.patch.multiple(
            pr_status,
            push_commands=mock.Mock(),
            gen_push_commands=mock.Mock(return_value=[]),
            **dict.fromkeys(self.GENERATORS, mock.Mock(return_value=[])),
        ):
            cfg = {"documents": {}}
            text = pr_status.dependency_document([], cfg, "/base", "now", "a: #b PR status", [], [])
        self.assertTrue(
            text.startswith('---\ntitle: "a: #b PR status"\n---\n\n# a: #b PR status\n\n'),
            text,
        )


class YamlStringTest(unittest.TestCase):
    """Tests for yaml_string."""

    def test_plain(self):
        """Words separated by spaces are not quoted."""
        self.assertEqual(pr_status.yaml_string("src PR status"), "src PR status")

    def test_quotes_non_strings(self):
        """A scalar that YAML would read as a boolean, null, or number is quoted."""
        for s in ["true", "null", "123", "1.5", "yes"]:
            self.assertEqual(pr_status.yaml_string(s), f'"{s}"')

    def test_does_not_escape_astral_characters(self):
        """A character outside the Basic Multilingual Plane is not escaped."""
        self.assertEqual(pr_status.yaml_string("src-\U0001f600"), '"src-\U0001f600"')


class CopyableCodeBlockTest(unittest.TestCase):
    """Tests for copyable_code_block."""

    def test_wraps_fenced_code_block(self):
        """The code block follows the copy button, inside an element that markdownlint permits."""
        self.assertEqual(
            pr_status.copyable_code_block("sh", ["cd /base && \\", 'echo "success"']),
            [
                "<!-- markdownlint-disable no-inline-html -->",
                '<div style="position:relative">',
                pr_status.COPY_BUTTON,
                "",
                "```sh",
                "cd /base && \\",
                'echo "success"',
                "```",
                "",
                "</div>",
                "<!-- markdownlint-enable no-inline-html -->",
            ],
        )

    def test_button_copies_without_final_newline(self):
        """The copy button removes the final newline of the code block's text."""
        self.assertIn(".textContent.replace(/\\n$/, '')", pr_status.COPY_BUTTON)


class GenPushCommandsTest(unittest.TestCase):
    """Tests for gen_push_commands."""

    CHAIN = ("cd /base && \\", "git-push-to \\", "  pr1 \\", "  pr2 && \\", 'echo "success"')
    NO_CHAIN = ("cd /base && \\", 'echo "success"')
    # The lines that end a section whose commands are CHAIN.
    BLOCK = (*pr_status.copyable_code_block("sh", list(CHAIN)), "")

    def generate(self, commands, conflicts_only, notes=()):
        """Run gen_push_commands on the given commands.

        Args:
            commands: the commands' lines, either CHAIN or NO_CHAIN
            conflicts_only: True to generate the "Dependency chains with conflicts" section;
                False to generate the "All dependency chains" section
            notes: the commands' notes, such as ["No working copy of upstream"]

        Returns:
            The section's lines.
        """
        chain_count = 1 if commands == self.CHAIN else 0
        result = pr_status.PushCommands(list(commands), list(notes), chain_count)
        return pr_status.gen_push_commands(result, "/base", conflicts_only)

    def test_suggests_resolve_conflicts_first(self):
        """The conflict-only section suggests resolve-conflicts before the commands."""
        lines = self.generate(self.CHAIN, conflicts_only=True)
        self.assertEqual(lines[:3], ["", "### Dependency chains with conflicts", ""])
        self.assertIn("`cd /base && resolve-conflicts`", lines[5])
        self.assertEqual(lines[-len(self.BLOCK) :], list(self.BLOCK))

    def test_empty_without_chains(self):
        """With no chain and no note, either section is empty."""
        for conflicts_only in [True, False]:
            with self.subTest(conflicts_only=conflicts_only):
                self.assertEqual(self.generate(self.NO_CHAIN, conflicts_only), [])

    def test_notes_without_chains(self):
        """With notes but no chain, only the section of all chains shows the notes."""
        notes = ["No working copy"]
        self.assertEqual(self.generate(self.NO_CHAIN, conflicts_only=True, notes=notes), [])
        self.assertEqual(
            self.generate(self.NO_CHAIN, conflicts_only=False, notes=notes),
            ["", "### All dependency chains", "", "No working copy.", ""],
        )

    def test_notes_with_chains(self):
        """With notes and a chain, the notes precede the commands."""
        self.assertEqual(
            self.generate(self.CHAIN, conflicts_only=False, notes=["No working copy"]),
            [
                "",
                "### All dependency chains",
                "",
                "No working copy.",
                "",
                *self.BLOCK,
            ],
        )

    def test_no_suggestion_for_all_chains(self):
        """The section of all chains does not suggest resolve-conflicts."""
        self.assertEqual(
            self.generate(self.CHAIN, conflicts_only=False),
            ["", "### All dependency chains", "", *self.BLOCK],
        )


class PushCommandsTest(unittest.TestCase):
    """Tests for push_commands."""

    @staticmethod
    def model():
        """Return a model of a repository whose every PR has a working copy.

        Returns:
            A stand-in for a Model, with the attributes that push_commands reads.
        """
        return types.SimpleNamespace(repo=types.SimpleNamespace(), update_cycle_affected=set())

    def test_pull_each_first_directory_once(self):
        """Each first directory is pulled once, before its first chain; no chain pulls it."""
        chains = [
            pr_status.PushChains([["up", "a", "b"], ["up", "c"], ["g", "d"]], [], True, [], []),
            pr_status.PushChains([["up2", "e"], ["up", "f"]], [], True, [], []),
        ]
        commands = pr_status.push_commands([self.model(), self.model()], chains, "/base")
        self.assertEqual(
            [line for line in commands.lines if line.startswith("git-push-to")],
            [
                "git-push-to up && \\",
                "git-push-to --no-pull-first \\",
                "git-push-to --no-pull-first \\",
                "git-push-to g && \\",
                "git-push-to --no-pull-first \\",
                "git-push-to up2 && \\",
                "git-push-to --no-pull-first \\",
                "git-push-to --no-pull-first \\",
            ],
        )
        self.assertEqual(commands.chain_count, 5)

    def test_no_pull_of_pushed_directory(self):
        """A first directory that an earlier chain pushed into is not pulled."""
        chains = [
            pr_status.PushChains(
                [["up", "a", "b"], ["b", "c"], ["up", "d"], ["b", "e"]], [], True, [], []
            ),
        ]
        commands = pr_status.push_commands([self.model()], chains, "/base")
        self.assertEqual(
            commands.lines,
            [
                "cd /base && \\",
                "git-push-to up && \\",
                "git-push-to --no-pull-first \\",
                "  up \\",
                "  a \\",
                "  b && \\",
                "git-push-to --no-pull-first \\",
                "  b \\",
                "  c && \\",
                "git-push-to --no-pull-first \\",
                "  up \\",
                "  d && \\",
                "git-push-to --no-pull-first \\",
                "  b \\",
                "  e && \\",
                'echo "success"',
            ],
        )

    def test_dormant_note(self):
        """The notes list the omitted dormant PRs with conflicts, not as lacking a working copy."""
        repo = types.SimpleNamespace(
            label="repo", links=lambda ns: ", ".join(f"#{n}" for n in ns), dormant_after_days=730
        )
        model = types.SimpleNamespace(
            repo=repo, update_cycle_affected=set(), open={1, 2, 3}, dormant_conflicting=[1]
        )
        chains = [pr_status.PushChains([], [1, 2, 3], True, [], [1, 3])]
        self.assertEqual(
            pr_status.push_commands([model], chains, "/base").notes,
            [
                "repo PRs with no working copy, which these commands omit: #2",
                (
                    "repo PRs whose head commit is more than 730 days old, which the dependency"
                    " chains with conflicts omit: #1"
                ),
            ],
        )


class GenUpdatingBranchesTest(unittest.TestCase):
    """Tests for gen_updating_branches."""

    @staticmethod
    def generate(chain_count, notes=()):
        """Run gen_updating_branches with the given chains and notes.

        Args:
            chain_count: the number of chains that the push commands run, such as 1
            notes: the push commands' notes, such as ["No working copy of upstream"]

        Returns:
            The section's lines.
        """
        commands = pr_status.PushCommands([], list(notes), chain_count)
        return pr_status.gen_updating_branches(commands)

    def test_empty_without_chains(self):
        """With no chain and no note, the section is empty."""
        self.assertEqual(self.generate(0), [])

    def test_heading_with_notes(self):
        """With a note but no chain, the section is just a heading."""
        lines = self.generate(0, ["No working copy"])
        self.assertEqual([line for line in lines if line], ["## Updating branches"])

    def test_heading_with_chains(self):
        """With a chain, the section is just a heading."""
        lines = self.generate(1)
        self.assertEqual([line for line in lines if line], ["## Updating branches"])


class SimpleSectionsTest(unittest.TestCase):
    """Tests for the sections of the dependency document when they have nothing to show."""

    def test_status_empty(self):
        """With no PR, the "status" section is empty."""
        self.assertEqual(pr_status.gen_status([]), [])

    def test_clusters_empty(self):
        """With no PR, the "clusters" section is empty."""
        self.assertEqual(pr_status.gen_clusters([], {}), [])

    def test_directories_empty(self):
        """With no other directory, the "directories" section is empty."""
        with mock.patch.object(pr_status, "scan_directories", return_value={}):
            self.assertEqual(pr_status.gen_directories([], {"directories": []}, "/base"), [])

    def test_optional_sections_empty(self):
        """With no PR, the optional sections are empty."""
        model = types.SimpleNamespace(
            repo=types.SimpleNamespace(name="repo"),
            open=set(),
            components=list,
            independent=list,
        )
        cfg = {"repos": {"repo": {}}}
        self.assertEqual(pr_status.gen_graph([model], cfg), [])
        self.assertEqual(pr_status.gen_details(model, cfg, "repo"), [])
        self.assertEqual(pr_status.gen_prerequisites(model, "repo"), [])
        self.assertEqual(pr_status.gen_independent(model, cfg, "repo"), [])

    def test_status_heading(self):
        """With a PR that conflicts with the default branch, the section has a heading."""
        repo = types.SimpleNamespace(
            label="repo",
            master_conflicts={1: ["file"]},
            default_branch="master",
            links=lambda ns: ", ".join(f"#{n}" for n in ns),
        )
        model = types.SimpleNamespace(
            repo=repo, cyclic=[], cycle_affected=set(), open=set(), dormant_conflicting=[]
        )
        self.assertEqual(
            pr_status.gen_status([model]),
            ["", "## Status", "", "* repo PRs that conflict with `master`: #1.", ""],
        )

    def test_status_cycle(self):
        """The section lists the PRs in a cycle and those after one, and names their mark."""
        repo = types.SimpleNamespace(
            label="repo",
            master_conflicts={},
            links=lambda ns: ", ".join(f"#{n}" for n in sorted(ns)),
        )
        model = types.SimpleNamespace(
            repo=repo,
            cyclic=[1, 2],
            cycle_affected={1, 2, 3},
            open=set(),
            dormant_conflicting=[],
        )
        arrow = pr_status.CYCLE_MARK
        self.assertEqual(
            pr_status.gen_status([model]),
            [
                "",
                "## Status",
                "",
                f"* repo PRs in a cycle of dependencies, marked {arrow}: #1, #2.",
                f"* repo PRs that depend on a cycle of dependencies, also marked {arrow}: #3.",
                "",
            ],
        )

    def test_status_landed_prerequisite(self):
        """The section lists the PRs whose descriptions name a landed prerequisite."""
        repo = types.SimpleNamespace(
            label="repo",
            master_conflicts={},
            default_branch="master",
            link=lambda n: f"#{n}",
            links=lambda ns: ", ".join(f"#{n}" for n in ns),
        )
        closed = {
            1: [pr_status.ClosedPr(5, "landed"), pr_status.ClosedPr(6, "landed")],
            2: [pr_status.ClosedPr(7, "closed")],
            3: [],
            4: [pr_status.ClosedPr(8, "landed")],
        }
        model = types.SimpleNamespace(
            repo=repo,
            cyclic=[],
            cycle_affected=set(),
            open={1, 2, 3, 4},
            stated_closed=closed,
            dormant_conflicting=[],
            update_direct={1: set(), 2: set(), 3: set(), 4: set()},
        )
        self.assertEqual(
            pr_status.gen_status([model]),
            [
                "",
                "## Status",
                "",
                (
                    "* repo PRs whose descriptions name a landed prerequisite:"
                    " #1 (#5, #6) and #4 (#8)."
                ),
                "",
            ],
        )

    def test_status_dormant(self):
        """The section lists the dormant PRs that the chains with conflicts would contain."""
        repo = types.SimpleNamespace(
            label="repo",
            master_conflicts={},
            default_branch="master",
            links=lambda ns: ", ".join(f"#{n}" for n in ns),
            dormant_after_days=730,
        )
        model = types.SimpleNamespace(
            repo=repo, cyclic=[], cycle_affected=set(), open=set(), dormant_conflicting=[1, 2]
        )
        self.assertEqual(
            pr_status.gen_status([model]),
            [
                "",
                "## Status",
                "",
                (
                    "* repo PRs whose head commit is more than 730 days old, which the"
                    " dependency chains with conflicts omit: #1, #2."
                ),
                "",
            ],
        )


class KeepTest(unittest.TestCase):
    """Tests for keep and for the filter of an unblocked document."""

    @staticmethod
    def model(assignees):
        """Return a model whose PR 1 has the given assignees.

        Returns:
            The model.
        """
        return types.SimpleNamespace(assignees=lambda _n: assignees)

    def test_all(self):
        """The filter "all" keeps every PR."""
        self.assertTrue(pr_status.keep(self.model(["a"]), 1, "all"))

    def test_unassigned(self):
        """The filter "unassigned" keeps only unassigned PRs."""
        self.assertTrue(pr_status.keep(self.model([]), 1, "unassigned"))
        self.assertFalse(pr_status.keep(self.model(["a"]), 1, "unassigned"))

    def test_unassigned_or(self):
        """The filter "unassigned_or" also keeps PRs assigned to one of its logins."""
        flt = {"unassigned_or": ["a"]}
        self.assertTrue(pr_status.keep(self.model([]), 1, flt))
        self.assertTrue(pr_status.keep(self.model(["a", "b"]), 1, flt))
        self.assertFalse(pr_status.keep(self.model(["b"]), 1, flt))


class LoadConfigTest(unittest.TestCase):
    """Tests for load_config."""

    def write(self, text):
        """Write a config file in a fresh directory, which becomes the current one.

        Args:
            text: the config file's contents.
        """
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(directory.name)
        Path(pr_status_config.CONFIG).write_text(text)

    def test_clone_found(self):
        """load_config finds a clone for a repository that names none."""
        self.write(json.dumps({"repos": {"a": {"gh": "o/a"}, "b": {"gh": "o/b", "clone": "x"}}}))
        entries = {"a-fork": pr_status.GitEntry("me", "a", "fix")}
        with (
            mock.patch.object(pr_status, "git_entries", return_value=entries),
            mock.patch.object(pr_status, "fork_source", return_value="o/a"),
        ):
            cfg = pr_status.load_config("pr-status")
        self.assertEqual(cfg["repos"]["a"]["clone"], str(Path.cwd() / "a-fork"))
        self.assertEqual(cfg["repos"]["b"]["clone"], "x")

    def test_no_clone(self):
        """A repository that names no clone, and has none, is an error."""
        self.write(json.dumps({"repos": {"a": {"gh": "o/a"}}}))
        with (
            mock.patch.object(pr_status, "git_entries", return_value={}),
            self.assertRaises(SystemExit) as cm,
        ):
            pr_status.load_config("pr-status")
        self.assertIn('repos.a has no "clone"', str(cm.exception.code))


# Clones of a fork me/git of git/git, on branches "master" and "x".
GIT_CLONES = {
    "git-fork-me": pr_status.GitEntry("me", "git", "master"),
    "git-fork-me-branch-x": pr_status.GitEntry("me", "git", "x"),
}

# Clones of o/tools, on branches "main" and "y".
TOOLS_CLONES = {
    "tools": pr_status.GitEntry("o", "tools", "main"),
    "tools-branch-y": pr_status.GitEntry("o", "tools", "y"),
}

# The repositories that "gh repo view" describes, as dicts parsed from its JSON, with keys
# "nameWithOwner", "parent", and "defaultBranchRef", by GitHub slug in lowercase, such as
# "o/tools".  The parent of o/jdk has an owner whose login has uppercase letters.
REPO_VIEWS = {
    "me/git": {
        "nameWithOwner": "me/git",
        "parent": {"owner": {"login": "git"}, "name": "git"},
        "defaultBranchRef": {"name": "master"},
    },
    "git/git": {
        "nameWithOwner": "git/git",
        "parent": None,
        "defaultBranchRef": {"name": "master"},
    },
    "gitgitgadget/git": {
        "nameWithOwner": "gitgitgadget/git",
        "parent": {"owner": {"login": "git"}, "name": "git"},
        "defaultBranchRef": {"name": "master"},
    },
    "u/git": {
        "nameWithOwner": "u/git",
        "parent": {"owner": {"login": "gitgitgadget"}, "name": "git"},
        "defaultBranchRef": {"name": "master"},
    },
    "o/tools": {
        "nameWithOwner": "o/tools",
        "parent": None,
        "defaultBranchRef": {"name": "main"},
    },
    "o/jdk": {
        "nameWithOwner": "o/jdk",
        "parent": {"owner": {"login": "Up"}, "name": "jdk"},
        "defaultBranchRef": {"name": "master"},
    },
    "me/jdk": {
        "nameWithOwner": "me/jdk",
        "parent": {"owner": {"login": "Up"}, "name": "jdk"},
        "defaultBranchRef": {"name": "master"},
    },
    "up/jdk": {
        "nameWithOwner": "up/jdk",
        "parent": None,
        "defaultBranchRef": {"name": "master"},
    },
}

# Clones of o/jdk, a downstream fork of up/jdk that takes PRs of its own.
JDK_CLONES = {
    "jdk": pr_status.GitEntry("o", "jdk", "master"),
    "jdk-branch-z": pr_status.GitEntry("o", "jdk", "z"),
}


class DefaultConfigTest(unittest.TestCase):
    """Tests for default_config."""

    def default_config(
        self,
        prs,
        entries=None,
        identity_error=False,
        other_prs=None,
        unlisted=frozenset(),
        repo_name=None,
    ):
        """Return the config that default_config constructs, given the open PRs on GitHub.

        What default_config writes to standard error is in self.stderr afterward, and the
        commands that it runs are in self.commands.

        Args:
            prs: the open PRs of git/git and of gitgitgadget/git, as dicts parsed from the
                JSON of "gh pr list", with keys "author", "baseRefName", "headRefName", and
                "headRepositoryOwner".
            entries: the git clones, as git_entries returns them; by default, GIT_CLONES and
                TOOLS_CLONES.
            identity_error: True if GitHub does not tell who the user is, as for the token of
                a GitHub App; then each `gh` command that needs to know, such as `gh api user`
                or `gh pr list --author @me`, fails.
            other_prs: the open PRs of other repositories, as prs gives them, by GitHub slug,
                such as "o/jdk"; by default, no other repository has an open PR.
            unlisted: the GitHub slugs, such as "o/jdk", of the repositories whose open PRs
                GitHub does not list; for each, `gh pr list` fails.
            repo_name: the repository name to pass to default_config, such as "tools", or
                None.

        Returns:
            The config, as default_config returns it.
        """
        if entries is None:
            entries = {**GIT_CLONES, **TOOLS_CLONES}
        if other_prs is None:
            other_prs = {}

        def fake_run(cmd):
            """Return what gh prints for the given command, whose user is "me".

            Args:
                cmd: a "gh repo view", "gh api user", or "gh pr list" command, as a list.

            Returns:
                What gh prints, such as the JSON of a repository.
            """
            self.commands.append(cmd)
            if cmd[1:3] == ["api", "user"] or "@me" in cmd:
                if identity_error:
                    stderr = "HTTP 403: Resource not accessible by integration"
                    raise pr_status.CommandError(1, cmd, "", stderr)
                if cmd[1:3] == ["api", "user"]:
                    return "me\n"
            if cmd[1:3] == ["pr", "list"]:
                repo = cmd[cmd.index("-R") + 1]
                if repo in unlisted:
                    raise pr_status.CommandError(1, cmd, "", "HTTP 502: Bad Gateway")
                repo_prs = prs if repo in {"git/git", "gitgitgadget/git"} else []
                repo_prs = other_prs.get(repo, repo_prs)
                if "--base" in cmd:
                    base = cmd[cmd.index("--base") + 1]
                    repo_prs = [pr for pr in repo_prs if pr["baseRefName"] == base]
                if "--author" in cmd:
                    return json.dumps([pr for pr in repo_prs if pr["author"]["login"] == "me"])
                return json.dumps(repo_prs)
            return json.dumps(REPO_VIEWS[cmd[3].lower()])

        def fake_fork_source(owner, name):
            """Return the GitHub slug of the parent of the given repository.

            Args:
                owner: the owner of a repository in REPO_VIEWS, such as "me".
                name: the repository's name, such as "git".

            Returns:
                The parent's GitHub slug in lowercase, such as "git/git", or None if the
                repository is not a fork.
            """
            parent = REPO_VIEWS[f"{owner}/{name}"]["parent"]
            return parent and f"{parent['owner']['login']}/{parent['name']}".lower()

        self.stderr = io.StringIO()
        self.commands = []
        with (
            mock.patch.object(pr_status, "git_entries", return_value=entries),
            mock.patch.object(pr_status, "run", side_effect=fake_run),
            mock.patch.object(pr_status, "fork_source", side_effect=fake_fork_source),
            mock.patch("sys.stderr", self.stderr),
        ):
            return pr_status.default_config("/base", repo_name)

    def reported(self, prs, identity_error=False):
        """Return the repositories that default_config reports on, given git/git's prs.

        Args:
            prs: git/git's open PRs, as default_config takes them.
            identity_error: True if GitHub does not tell who the user is, as default_config
                takes it.

        Returns:
            The GitHub slugs, such as "o/tools", of the repositories in the config.
        """
        cfg = self.default_config(prs, identity_error=identity_error)
        return sorted(r["gh"] for r in cfg["repos"].values())

    @staticmethod
    def pr(author, owner, branch, base="master"):
        """Return a PR by the given author from a branch of owner's repository.

        Args:
            author: the login of the PR's author, such as "me".
            owner: the owner of the PR's head repository, such as "me", or None if GitHub
                does not know the head repository, as when it has been deleted.
            branch: the PR's head branch, such as "x".
            base: the PR's base branch, such as "master".

        Returns:
            The PR, as a dict like those parsed from the JSON of "gh pr list".
        """
        return {
            "author": {"login": author},
            "baseRefName": base,
            "headRefName": branch,
            "headRepositoryOwner": None if owner is None else {"login": owner},
        }

    def test_no_own_pr(self):
        """git/git, none of whose open PRs is the user's, is not reported on."""
        self.assertEqual(self.reported([self.pr("other", "other", "x")]), ["o/tools"])
        self.assertIn("skipping git/git, which has no open PR of yours", self.stderr.getvalue())

    def test_own_pr(self):
        """git/git is reported on if the user wrote one of its open PRs."""
        self.assertEqual(self.reported([self.pr("me", "me", "z")]), ["git/git", "o/tools"])

    def test_pr_with_working_copy(self):
        """git/git is reported on if one of its open PRs has a working copy."""
        self.assertEqual(self.reported([self.pr("bot", "me", "x")]), ["git/git", "o/tools"])

    def test_pr_with_working_copy_owner_in_uppercase(self):
        """A PR's head repository owner matches a clone's owner regardless of case."""
        self.assertEqual(self.reported([self.pr("bot", "Me", "x")]), ["git/git", "o/tools"])

    def test_pr_without_head_repository(self):
        """A PR whose head repository GitHub does not know has no working copy."""
        self.assertEqual(self.reported([self.pr("bot", None, "x")]), ["o/tools"])

    def test_pr_with_working_copy_unknown_user(self):
        """A PR with a working copy counts even if GitHub does not tell who the user is."""
        prs = [self.pr("bot", "me", "x")]
        self.assertEqual(self.reported(prs, identity_error=True), ["git/git", "o/tools"])
        # The warning names the command that failed.
        self.assertIn("--author @me", self.stderr.getvalue())

    def test_fork_of_gitgitgadget_without_own_pr(self):
        """gitgitgadget/git, none of whose open PRs is the user's, is not reported on."""
        entries = {
            "git-fork-u": pr_status.GitEntry("u", "git", "master"),
            "git-fork-u-branch-x": pr_status.GitEntry("u", "git", "x"),
            **TOOLS_CLONES,
        }
        cfg = self.default_config([self.pr("other", "other", "x")], entries=entries)
        self.assertEqual([r["gh"] for r in cfg["repos"].values()], ["o/tools"])
        self.assertIn(
            "skipping gitgitgadget/git, which has no open PR of yours", self.stderr.getvalue()
        )

    def test_downstream_fork_with_prs(self):
        """A fork with open PRs stands for itself if no clone is of its parent."""
        cfg = self.default_config(
            [], entries=JDK_CLONES, other_prs={"o/jdk": [self.pr("other", "other", "x")]}
        )
        self.assertEqual([r["gh"] for r in cfg["repos"].values()], ["o/jdk"])

    def test_fork_with_prs_and_clone_of_parent(self):
        """A fork with open PRs stands for its parent if a clone is of the parent."""
        entries = {**JDK_CLONES, "jdk-up": pr_status.GitEntry("up", "jdk", "master")}
        cfg = self.default_config(
            [], entries=entries, other_prs={"o/jdk": [self.pr("other", "other", "x")]}
        )
        self.assertEqual([r["gh"] for r in cfg["repos"].values()], ["up/jdk"])

    def test_fork_with_prs_not_to_default_branch(self):
        """A fork stands for its parent if none of its open PRs is to its default branch."""
        cfg = self.default_config(
            [], entries=JDK_CLONES, other_prs={"o/jdk": [self.pr("me", "o", "y", base="z")]}
        )
        self.assertEqual([r["gh"] for r in cfg["repos"].values()], ["up/jdk"])

    def test_fork_whose_prs_are_unlisted(self):
        """A fork stands for itself, after a message, if GitHub does not list its PRs."""
        cfg = self.default_config([], entries=JDK_CLONES, unlisted={"o/jdk"})
        self.assertEqual([r["gh"] for r in cfg["repos"].values()], ["o/jdk"])
        self.assertIn("cannot list the open PRs of o/jdk", self.stderr.getvalue())
        self.assertIn("o/jdk stands for itself, not for its parent Up/jdk", self.stderr.getvalue())

    def test_owner_of_most_clones(self):
        """The repository of a group of clones is the one that most of them are clones of."""
        # me/jdk, a fork of up/jdk with no open PRs, would stand for up/jdk.
        entries = {"aaa-jdk": pr_status.GitEntry("me", "jdk", "master"), **JDK_CLONES}
        cfg = self.default_config(
            [], entries=entries, other_prs={"o/jdk": [self.pr("other", "other", "x")]}
        )
        self.assertEqual([r["gh"] for r in cfg["repos"].values()], ["o/jdk"])

    def test_fork_without_prs(self):
        """A fork without open PRs stands for its parent."""
        cfg = self.default_config([], entries=JDK_CLONES)
        self.assertEqual([r["gh"] for r in cfg["repos"].values()], ["up/jdk"])

    def test_repo_name(self):
        """With a repository name, the config describes that repository and reads no other."""
        prs = [self.pr("me", "me", "z")]
        cfg = self.default_config(prs, repo_name="Tools")
        self.assertEqual([r["gh"] for r in cfg["repos"].values()], ["o/tools"])
        self.assertTrue(self.commands)
        self.assertFalse([c for c in self.commands if "git" in " ".join(c)], self.commands)
        cfg = self.default_config(prs, repo_name="git")
        self.assertEqual([r["gh"] for r in cfg["repos"].values()], ["git/git"])
        # A repository that the config without the name would not describe is not
        # described, and that is not an error.
        cfg = self.default_config([self.pr("other", "other", "x")], repo_name="git")
        self.assertEqual(cfg["repos"], {})
        self.assertEqual(cfg["order"], [])
        cfg = self.default_config(prs, repo_name="unknown")
        self.assertEqual(cfg["repos"], {})
        self.assertEqual(self.commands, [])

    def test_only_git_git_without_own_pr(self):
        """With only clones of git/git, none of whose open PRs is the user's, says so."""
        with self.assertRaises(pr_status.ConfigError) as cm:
            self.default_config([self.pr("other", "other", "x")], entries=GIT_CLONES)
        self.assertEqual(
            str(cm.exception), "no pr-status-config.json and no GitHub repository to report on"
        )
        self.assertIn("skipping git/git, which has no open PR of yours", self.stderr.getvalue())


# Clones of the repositories o/a and o/b, of a fork of o/a, of an unrelated repository
# named "a", and of a repository that is not on GitHub.
CLONES = {
    "a-fork": pr_status.GitEntry("me", "a", "main"),
    "a-feature": pr_status.GitEntry("o", "a", "feature"),
    "a": pr_status.GitEntry("o", "a", "main"),
    "b": pr_status.GitEntry("o", "b", "main"),
    "a-other": pr_status.GitEntry("other", "a", "main"),
    "a-local": pr_status.GitEntry("", "a", "main"),
}
# The repository that each owner's GitHub repository "a" is a fork of, as fork_source reports.
SOURCES = {"me": "o/a", "other": None}


class FindCloneTest(unittest.TestCase):
    """Tests for find_clone."""

    def find(self, names, default_branch):
        """Return the clone that find_clone finds among the given CLONES, for o/a.

        Args:
            names: the names of some entries of CLONES.
            default_branch: what find_clone calls to read the default branch.

        Returns:
            The clone's name, or None if find_clone finds none.
        """
        entries = {d: CLONES[d] for d in names}
        with (
            mock.patch.object(pr_status, "git_entries", return_value=entries),
            mock.patch.object(pr_status, "fork_source", side_effect=lambda o, _: SOURCES[o]),
        ):
            clone = pr_status.find_clone("/base", "O", "A", default_branch)
        return clone and Path(clone).name

    def test_prefers_upstream_default_branch(self):
        """A clone of the upstream repository, on its default branch, is preferred."""
        self.assertEqual(self.find(CLONES, lambda: "main"), "a")

    def test_lone_clone_of_a_fork(self):
        """A lone clone of a fork is found without reading the default branch."""
        names = ["a-fork", "a-other", "a-local", "b"]
        self.assertEqual(self.find(names, mock.Mock(side_effect=AssertionError)), "a-fork")

    def test_none(self):
        """A clone of an unrelated repository, or of one not on GitHub, is not found."""
        self.assertIsNone(self.find(["a-other", "a-local", "b"], lambda: "main"))


def config_repo(**extra):
    """Return a Repo made from a config entry that has the required keys and extra.

    Args:
        extra: config keys, such as default_branch, in addition to the required ones.

    Returns:
        A Repo whose GitHub slug is "Owner/Repo", and that has no PRs.
    """
    return pr_status.Repo(
        "repo",
        {
            "gh": "Owner/Repo",
            "clone": "/base/repo",
            "prefix": "#",
            "label": "repo",
            "node_prefix": "pr",
            "default_branch": "master",
            **extra,
        },
    )


class DormantPrsTest(unittest.TestCase):
    """Tests for dormant_prs."""

    def test_old_head_commits_are_dormant(self):
        """A PR whose head commit is older than the threshold is dormant; a newer one is not."""
        repo = config_repo(dormant_after_days=10)
        repo.prs = {1: {"headRefOid": "aaa"}, 2: {"headRefOid": "bbb"}, 3: {"headRefOid": "ccc"}}
        now = int(time.time())
        # The clone lacks PR 3's head commit, so git prints nothing for it.
        log = f"aaa {now - 11 * 86400}\nbbb {now - 9 * 86400}\n"
        with mock.patch.object(pr_status, "run", return_value=log) as run:
            self.assertEqual(pr_status.dormant_prs(repo), {1})
        self.assertEqual(run.call_args.args[0][:3], ["git", "-C", "/base/repo"])
        self.assertIn("--ignore-missing", run.call_args.args[0])

    def test_null_makes_no_pr_dormant(self):
        """With "dormant_after_days" null, no PR is dormant, and git does not run."""
        repo = config_repo(dormant_after_days=None)
        repo.prs = {1: {"headRefOid": "aaa"}}
        with mock.patch.object(pr_status, "run") as run:
            self.assertEqual(pr_status.dormant_prs(repo), set())
        run.assert_not_called()

    def test_default(self):
        """The default threshold is DEFAULT_DORMANT_AFTER_DAYS."""
        self.assertEqual(
            config_repo().dormant_after_days, pr_status_config.DEFAULT_DORMANT_AFTER_DAYS
        )


class DormantConflictingTest(unittest.TestCase):
    """Tests for Model.dormant_conflicting."""

    def test_only_prs_that_the_chains_with_conflicts_would_contain(self):
        """An omitted dormant PR with no conflict, or in or after a cycle, is not listed."""
        model = dormant_model(
            {1: set(), 2: {1}, 3: set(), 4: set(), 5: set()},
            {2: ["file"], 4: ["file"]},
            dormant={1, 2, 3, 4},
            cycle_affected={4},
        )
        self.assertEqual(model.dormant_omitted, {1, 2, 3})
        self.assertEqual(model.dormant_conflicting, [1, 2])


class DefaultBranchTest(unittest.TestCase):
    """Tests for repo_default_branch and github_default_branch."""

    def setUp(self):
        """Forget every default branch that GitHub has reported."""
        patcher = mock.patch.dict(pr_status.GITHUB_DEFAULT_BRANCHES, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_configured(self):
        """A default branch that the config names is used without asking GitHub."""
        with mock.patch.object(pr_status, "run") as run:
            self.assertEqual(config_repo(default_branch="trunk").default_branch, "trunk")
        run.assert_not_called()

    def test_from_github(self):
        """If the config names no default branch, GitHub is asked, once."""
        rc = {"gh": "Owner/Repo"}
        with mock.patch.object(pr_status, "run", return_value="main\n") as run:
            self.assertEqual(pr_status.repo_default_branch(rc), "main")
            self.assertEqual(pr_status.repo_default_branch(rc), "main")
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][:4], ["gh", "repo", "view", "Owner/Repo"])

    def test_recorded(self):
        """A default branch that is already recorded is used without asking GitHub."""
        pr_status.GITHUB_DEFAULT_BRANCHES["Owner/Repo"] = "trunk"
        with mock.patch.object(pr_status, "run") as run:
            self.assertEqual(pr_status.repo_default_branch({"gh": "Owner/Repo"}), "trunk")
        run.assert_not_called()


class LoadModelsTest(unittest.TestCase):
    """Tests for load_models and omitted_repositories."""

    def setUp(self):
        """Forget every default branch that GitHub has reported."""
        patcher = mock.patch.dict(pr_status.GITHUB_DEFAULT_BRANCHES, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def load(self, failing_command):
        """Load the models of two repositories, "bad" and "good", where one command fails.

        Args:
            failing_command: the first word of the command that fails for repository
                "bad":  "gh" fails to read its default branch, and "pr-merge-analysis"
                fails to analyze its open PRs.

        Returns:
            The models that load_models returned, and what it printed on standard error.
        """
        cfg = pr_status_config.with_defaults(
            {
                "repos": {
                    "bad": {"gh": "Owner/Bad", "clone": "/base/bad"},
                    "good": {"gh": "Owner/Good", "clone": "/base/good", "default_branch": "main"},
                }
            }
        )

        def run(cmd):
            if cmd[0] == "gh" and failing_command == "gh":
                raise pr_status.CommandError(1, cmd, "", "GraphQL: Could not resolve\n")
            return "main\n"

        def load_repo(repo, pairwise):  # ruff: ignore[unused-function-argument]
            if repo.name == "bad" and failing_command == "pr-merge-analysis":
                raise pr_status.CommandError(1, ["pr-merge-analysis"], "", "fatal: no repo\n")

        with (
            mock.patch.object(pr_status, "run", side_effect=run),
            mock.patch.object(pr_status, "load_repo", side_effect=load_repo),
            mock.patch.object(
                pr_status, "Model", side_effect=lambda repo, _cfg: types.SimpleNamespace(repo=repo)
            ),
            mock.patch.object(pr_status, "unite_partners"),
            mock.patch("sys.stderr", new_callable=io.StringIO) as stderr,
        ):
            models = pr_status.load_models(cfg)
        self.assertEqual(pr_status.omitted_repositories(cfg, models), ["bad"])
        return models, stderr.getvalue()

    def test_unreadable_default_branch(self):
        """A repository whose default branch GitHub cannot report is omitted, with a warning."""
        models, stderr = self.load("gh")
        self.assertEqual([m.repo.name for m in models], ["good"])
        self.assertIn("pr-status: warning: skipping Owner/Bad in /base/bad", stderr)
        self.assertIn("GraphQL: Could not resolve", stderr)

    def test_unanalyzable_prs(self):
        """A repository whose open PRs cannot be analyzed is omitted, with a warning."""
        models, stderr = self.load("pr-merge-analysis")
        self.assertEqual([m.repo.name for m in models], ["good"])
        self.assertIn("pr-status: warning: skipping Owner/Bad in /base/bad", stderr)
        self.assertIn("pr-merge-analysis failed:\nfatal: no repo", stderr)


class AuthorColumnTest(unittest.TestCase):
    """Tests for the "Author" column of the tables of PRs."""

    @staticmethod
    def model(**extra):
        """Return a model whose repository has one open PR, #1, which has no prerequisite.

        Args:
            extra: config keys of the repository, such as show_author.

        Returns:
            The model, whose PR was opened by octocat.
        """
        repo = config_repo(**extra)
        repo.prs = {1: {"author": {"login": "octocat"}, "title": "Fix it"}}
        return types.SimpleNamespace(
            repo=repo,
            open={1},
            in_graph=lambda _: True,
            external={1: []},
            direct={1: set()},
            independent=lambda: [1],
            assigned_to=lambda _: "",
            unresolved_threads=lambda _: "✅",
            cycle_affected=set(),
            is_blocked=lambda _: False,
        )

    def tables(self, master_conflicts=None, **extra):
        """Return the tables of the "details" and "independent" sections.

        Args:
            master_conflicts: a map from the number of each PR that conflicts with the
                default branch to the conflicting files, such as {1: ["a.txt"]}, as
                Repo.master_conflicts.
            extra: config keys of the repository, such as show_author.

        Returns:
            The lines of the two tables, without the section headings:  each line that starts
            with "|", including each table's header and separator rows.
        """
        model = self.model(**extra)
        model.repo.master_conflicts = master_conflicts or {}
        cfg = {"repos": {"repo": {}}}
        with mock.patch.multiple(
            pr_status,
            branch_contains=mock.Mock(return_value="not applicable"),
            textual_conflicts=mock.Mock(return_value="none"),
        ):
            details = pr_status.gen_details(model, cfg, None)
            independent = pr_status.gen_independent(model, cfg, None)
        return [line for line in details + independent if line.startswith("|")]

    def test_shown_by_default(self):
        """Without "show_author" in the config, each table has an "Author" column."""
        link = "[#1](https://github.com/Owner/Repo/pull/1)"
        self.assertEqual(
            self.tables(),
            [
                (
                    "| PR | Author | Assigned to | Depends on | Stated in description"
                    " | Branch contains prerequisites' commits |"
                ),
                "| --- | --- | --- | --- | --- | --- |",
                f"| {link} Fix it | octocat | | none | not applicable | not applicable |",
                "| PR | Author | Assigned to | Unresolved threads | Title | Textual conflicts |",
                "| --- | --- | --- | --- | --- | --- |",
                f"| {link} | octocat | | ✅ | Fix it | none |",
            ],
        )

    def test_details_shows_master_conflict(self):
        """The details of a PR with no prerequisite show that it conflicts with master."""
        link = "[#1](https://github.com/Owner/Repo/pull/1)"
        self.assertEqual(
            self.tables(master_conflicts={1: ["a.txt"]})[2],
            f"| {link} Fix it | octocat | | none (and `master` 🔀)"
            " | not applicable | not applicable |",
        )

    def test_hidden_if_configured(self):
        """With "show_author": false, no table has an "Author" column."""
        tables = self.tables(show_author=False)
        self.assertNotIn("Author", "".join(tables))
        self.assertNotIn("octocat", "".join(tables))


class ExcludedByDecisionTest(unittest.TestCase):
    """Tests for the "Excluded by decision" section of an unblocked document."""

    @staticmethod
    def section(excluded, open_prs):
        """Return the "Excluded by decision" section of an unblocked document.

        The document reports on one repository, none of whose open PRs is unblocked.

        Args:
            excluded: the repository's "excluded" config entry.
            open_prs: the numbers of the repository's open PRs.

        Returns:
            The section, without its heading; or None if the document has no such section.
        """
        repo = config_repo()
        repo.prs = {n: {} for n in open_prs}
        model = types.SimpleNamespace(
            repo=repo, excluded=set(excluded["prs"]), unblocked=list, blocked=list
        )
        cfg = {
            "documents": {"dependencies": "pr-status.md"},
            "repos": {"repo": {"excluded": excluded}},
        }
        doc = {"file": "unblocked.md", "title": "Unblocked"}
        text = pr_status.unblocked_doc([model], cfg, "/base", doc, "now")
        parts = text.split("## Excluded by decision\n\n")
        return parts[1].split("\n\n")[0] if len(parts) > 1 else None

    def test_reason(self):
        """The reason, if the config gives one, describes the excluded PRs."""
        self.assertEqual(
            self.section({"prs": [7], "reason": "#7 will not land."}, {7}),
            "* repo: #7 will not land.",
        )

    def test_no_reason(self):
        """Without a reason, the excluded PRs that are open are listed."""
        self.assertEqual(
            self.section({"prs": [9, 7, 5]}, {7, 9}),
            "* repo: [#7](https://github.com/Owner/Repo/pull/7) and"
            " [#9](https://github.com/Owner/Repo/pull/9).",
        )

    def test_none_open(self):
        """If no excluded PR is open, the section is omitted, even if it has a reason."""
        self.assertIsNone(self.section({"prs": [5], "reason": "#5 will not land."}, {7}))


if __name__ == "__main__":
    unittest.main()
