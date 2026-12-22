from datetime import date
from dataclasses import replace
import unittest

from Machine_Learning.historical_builds import Build, BuildLibrary, BuildLock, HistoricalBuild, TeammateBuildSupport
from Machine_Learning.recommender_baseline import Pokemon, Roster


class BuildAssignmentTests(unittest.TestCase):
    def setUp(self):
        self.roster = [Pokemon(slot, slot, f"form-{slot}") for slot in range(1, 7)]
        self.options = [
            Build(pokemon, f"item-{index}", "ability", "normal", ("a", "b", "c", "d"))
            for index, pokemon in enumerate(self.roster)
        ]

    def test_assigns_an_intact_alternative_to_resolve_item_conflicts(self):
        first, second, *rest = self.options
        other_first = replace(first, item=second.item, ability="other-ability", moves=("a", "b", "c", "e"))
        popular_second = replace(second, item=first.item)
        observations = [
            *([HistoricalBuild(10, first)] * 5),
            *([HistoricalBuild(11, other_first)] * 3),
            *([HistoricalBuild(12, popular_second)] * 4),
            HistoricalBuild(13, replace(second, item="rare-item")),
            *(HistoricalBuild(14, build) for build in rest),
        ]

        team = BuildLibrary(observations).assign(self.roster)

        self.assertEqual([option.build.pokemon for option in team], self.roster)
        self.assertEqual(len({option.build.item for option in team}), 6)
        self.assertEqual(team[0].build, other_first)
        self.assertEqual(team[0].example_team_id, 11)
        self.assertEqual(team[1].build, popular_second)

    def test_reports_missing_builds_and_unresolvable_item_conflicts(self):
        first, second, *rest = self.options
        library = BuildLibrary(HistoricalBuild(10, build) for build in [first, *rest])
        with self.assertRaisesRegex(ValueError, "No complete historical build for: form-2"):
            library.assign(self.roster)

        duplicate_item = replace(second, item=first.item)
        library = BuildLibrary(HistoricalBuild(10, build) for build in [first, duplicate_item, *rest])
        with self.assertRaisesRegex(ValueError, "Item Clause"):
            library.assign(self.roster)

    def test_assignment_preserves_item_and_move_locks_on_intact_sets(self):
        first, *rest = self.options
        locked_set = replace(first, item="locked-item", moves=("a", "b", "c", "locked-move"))
        rows = [HistoricalBuild(1, first), HistoricalBuild(2, first), HistoricalBuild(3, locked_set)]
        library = BuildLibrary(rows + [HistoricalBuild(4, build) for build in rest])
        lock = BuildLock(item="locked-item", moves=frozenset({"b", "locked-move"}))

        self.assertEqual(library.assign(self.roster)[0].build, first)
        self.assertEqual(library.assign(self.roster, locks={first.pokemon.form_id: lock})[0].build, locked_set)
        with self.assertRaisesRegex(ValueError, "matching the build locks"):
            library.assign(self.roster, locks={first.pokemon.form_id: BuildLock(item="unknown")})

    def test_keeps_crowned_form_item_and_requires_four_distinct_moves(self):
        crowned = Pokemon(7, 889, "zamazenta-crowned")
        shield = Build(crowned, "rusted-shield", "dauntless-shield", "dragon", ("a", "b", "c", "d"))
        self.assertTrue(shield.is_complete())
        self.assertFalse(replace(shield, item="leftovers").is_complete())
        self.assertFalse(replace(shield, moves=("a", "b", "c", "c")).is_complete())

    def test_teammate_support_can_select_a_different_intact_set_for_same_item(self):
        first, *rest = self.options
        contextual = replace(first, moves=("a", "b", "c", "e"))
        near = Roster(1, 1, date(2026, 4, 1), "I", tuple(self.roster))
        unrelated_team = (self.roster[0], *(Pokemon(i, i, f"other-{i}") for i in range(7, 12)))
        far = [
            Roster(i, 1, date(2026, 4, 1), "I", unrelated_team)
            for i in (2, 3)
        ]
        observations = [
            HistoricalBuild(1, contextual),
            *(HistoricalBuild(roster.team_id, first) for roster in far),
            *(HistoricalBuild(1, build) for build in rest),
        ]
        library = BuildLibrary(observations)
        model = TeammateBuildSupport(observations, [near, *far])
        evidence = model.evidence(self.roster)

        self.assertEqual(library.assign(self.roster)[0].build, first)
        zero = model.weighted_support(evidence, 0, 0)
        self.assertEqual(library.assign(self.roster, context_support=zero), library.assign(self.roster))
        weighted = model.weighted_support(evidence, 4, 0)
        assigned = library.assign(self.roster, context_support=weighted)
        self.assertEqual(assigned[0].build, contextual)
        self.assertEqual(len({option.build.item for option in assigned}), 6)

    def test_restricted_pair_bonus_requires_both_matching_forms(self):
        miraidon = Pokemon(20, 1008, "miraidon")
        calyrex_ice = Pokemon(21, 898, "calyrex-ice")
        calyrex_shadow = Pokemon(22, 898, "calyrex-shadow")
        near = Roster(1, 1, date(2026, 4, 1), "I", (miraidon, calyrex_ice, *self.roster[:4]))
        historical = HistoricalBuild(near.team_id, self.options[0])
        model = TeammateBuildSupport([historical], [near])

        overlap, pair = model.evidence(near.pokemon)
        self.assertEqual(overlap[historical.build], 1)
        self.assertEqual(pair[historical.build], 1)

        _, pair = model.evidence((miraidon, calyrex_shadow, *self.roster[:4]))
        self.assertEqual(pair[historical.build], 0)
