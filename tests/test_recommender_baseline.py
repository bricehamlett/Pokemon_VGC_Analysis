from datetime import date
import unittest

from Machine_Learning.recommender_baseline import (
    CompletionBaselines,
    Pokemon,
    Roster,
    collect_rosters,
    evaluate,
    leave_one_out,
    split_by_date,
)


def pokemon(number):
    return Pokemon(number, number, f"form-{number}")


def roster(team_id, event_id, day, members):
    return Roster(team_id, event_id, date(2026, 4, day), "I", tuple(members))


class RosterDatasetTests(unittest.TestCase):
    def test_reads_six_slots_and_rejects_duplicate_species_across_forms(self):
        rows = [(1, 2, date(2026, 4, 1), "I", slot, slot, slot, f"form-{slot}")
                for slot in range(1, 7)]
        team, = collect_rosters(rows)
        self.assertEqual(len(team.pokemon), 6)
        self.assertEqual(len(list(leave_one_out(team))), 6)

        rows[-1] = (*rows[-1][:6], 1, "alternate-form")
        with self.assertRaisesRegex(ValueError, "six distinct species"):
            collect_rosters(rows)

    def test_keeps_entire_dates_together_and_leaves_nonempty_splits(self):
        members = [pokemon(i) for i in range(1, 7)]
        rosters = [roster(day, 100 - day, day, members) for day in range(1, 6)]
        rosters.append(roster(6, 101, 4, members))

        splits = split_by_date(rosters)
        self.assertEqual([{item.event_date.day for item in split} for split in splits],
                         [{1, 2, 3}, {4}, {5}])
        self.assertEqual(len(splits[1]), 2)


class CompletionBaselineTests(unittest.TestCase):
    def test_cooccurrence_uses_partners_and_excludes_other_forms_of_visible_species(self):
        seed, partner, popular, *fillers = [pokemon(i) for i in range(1, 8)]
        other_form = Pokemon(8, seed.species_id, "seed-other-form")
        training = [
            roster(i, 1, 1, [seed, partner, *fillers]) for i in range(10)
        ] + [
            roster(i + 10, 1, 1, [other_form, popular, *fillers]) for i in range(20)
        ]
        model = CompletionBaselines(training)

        popularity = model.rank([seed])
        conditioned = model.rank([seed], cooccurrence=True)
        self.assertLess(popularity.index(popular), popularity.index(partner))
        self.assertLess(conditioned.index(partner), conditioned.index(popular))
        self.assertNotIn(other_form, conditioned)
        self.assertEqual(model.rank([pokemon(99)], cooccurrence=True), model.rank([]))

    def test_unseen_target_is_counted_as_a_miss_in_both_metrics(self):
        members = [pokemon(i) for i in range(1, 7)]
        model = CompletionBaselines([roster(1, 1, 1, members)])
        holdout = roster(2, 2, 2, [*members[:5], pokemon(99)])

        by_event, overall = evaluate([holdout], model)

        self.assertEqual(len(by_event), 2)
        for scores in overall.values():
            self.assertEqual((scores.examples, scores.unseen, scores.hits), (6, 1, 5))
            self.assertLess(scores.reciprocal_ranks / scores.examples, 1.0)
