from datetime import date
import unittest

from Machine_Learning.recommender_baseline import CompletionBaselines, Pokemon, Roster
from Machine_Learning.team_generator import RESTRICTED_SPECIES, TeamGenerator, load_eligible_forms


class TeamGeneratorTests(unittest.TestCase):
    def setUp(self):
        self.miraidon = Pokemon(1, 1008, "miraidon")
        self.calyrex = Pokemon(2, 898, "calyrex-ice")
        self.kyogre = Pokemon(3, 382, "kyogre")
        self.indeedee = Pokemon(4, 876, "indeedee-female")
        self.other_indeedee = Pokemon(5, 876, "indeedee-male")
        self.mew = Pokemon(6, 151, "mew")
        self.squirtle = Pokemon(7, 7, "squirtle")
        self.support = (
            Pokemon(8, 727, "incineroar"),
            Pokemon(9, 591, "amoonguss"),
            Pokemon(10, 479, "rotom-wash"),
            Pokemon(11, 702, "dedenne"),
            Pokemon(12, 812, "rillaboom"),
            Pokemon(13, 149, "dragonite"),
        )
        roster_members = [
            (self.miraidon, self.indeedee, *self.support[:4]),
            (self.calyrex, self.kyogre, self.other_indeedee, *self.support[3:]),
            (self.mew, *self.support[:5]),
        ]
        training = [
            Roster(index, 1, date(2026, 4, 1), "I", members)
            for index, members in enumerate(roster_members)
        ]
        catalog = (*self.support, self.miraidon, self.calyrex, self.kyogre, self.indeedee,
                   self.other_indeedee, self.mew, self.squirtle)
        self.generator = TeamGenerator(CompletionBaselines(training), catalog, load_eligible_forms())

    def test_generates_valid_repeatable_unique_teams_for_all_starting_sizes(self):
        lock_order = (self.squirtle, self.indeedee, self.miraidon, self.calyrex, *self.support[:1])
        for size in range(6):
            with self.subTest(size=size):
                locked = lock_order[:size]
                names = [pokemon.name for pokemon in locked]
                teams = self.generator.generate(names, count=3, seed=42)
                self.assertEqual(len(teams), 3)
                self.assertEqual(teams, self.generator.generate(names, count=3, seed=42))
                self.assertEqual(len({frozenset(team) for team in teams}), 3)
                for team in teams:
                    self.assertEqual(team[:size], locked)
                    self.assertEqual(len(team), 6)
                    self.assertEqual(len({pokemon.species_id for pokemon in team}), 6)
                    self.assertEqual(sum(p.species_id in RESTRICTED_SPECIES for p in team), 2)
                    self.assertNotIn(self.mew, team)

    def test_reserves_last_two_slots_for_restricted_pokemon(self):
        locked = self.support[:4]
        teams = self.generator.generate([p.name for p in locked], count=3, seed=42)
        self.assertEqual(len(teams), 3)
        for team in teams:
            self.assertEqual(team[:4], locked)
            self.assertTrue(all(p.species_id in RESTRICTED_SPECIES for p in team[4:]))

    def test_fills_last_slot_with_the_required_kind_for_either_scorer(self):
        for use_custom_ranker in (False, True):
            with self.subTest(use_custom_ranker=use_custom_ranker):
                if use_custom_ranker:
                    self.generator.ranker = lambda partial: [*self.support, self.calyrex, self.kyogre]
                one_restricted = (*self.support[:4], self.miraidon)
                two_restricted = (*self.support[:3], self.miraidon, self.kyogre)
                for locked, needs_restricted in ((one_restricted, True), (two_restricted, False)):
                    team, = self.generator.generate([p.name for p in locked], count=1, seed=42)
                    self.assertEqual(team[:5], locked)
                    self.assertEqual(team[-1].species_id in RESTRICTED_SPECIES, needs_restricted)

    def test_rejects_bad_starting_rosters(self):
        cases = (
            (["made-up"], "Unknown Pokémon form"),
            (["mew"], "ineligible"),
            (["indeedee-female", "indeedee-male"], "duplicate species"),
            (["miraidon", "kyogre", "calyrex-ice"], "at most two"),
            ([p.name for p in self.support[:5]], "too few open slots"),
            ([p.name for p in self.support], "zero to five"),
        )
        for locks, error in cases:
            with self.subTest(locks=locks), self.assertRaisesRegex(ValueError, error):
                self.generator.generate(locks)

    def test_eligibility_distinguishes_forms(self):
        allowed = load_eligible_forms()
        self.assertIn("palafin-zero", allowed)
        self.assertNotIn("palafin-hero", allowed)
        self.assertIn("tauros-paldea-aqua-breed", allowed)
        self.assertNotIn("charizard-mega-x", allowed)
        self.assertIn("zacian-crowned", allowed)
        self.assertIn("zamazenta-crowned", allowed)
