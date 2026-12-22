from collections import Counter
from datetime import date
from importlib.util import find_spec
import unittest
from unittest.mock import patch

from Machine_Learning.recommender_baseline import CompletionBaselines, Pokemon, Roster

HAS_TORCH = find_spec("torch") is not None
if HAS_TORCH:
    import torch

    from Machine_Learning.pytorch_recommender import (
        CandidateVocabulary,
        MaskedTeamModel,
        NeuralRanker,
        compare_models,
        make_examples,
        train_model,
    )


@unittest.skipUnless(HAS_TORCH, "PyTorch is optional")
class NeuralCompletionTests(unittest.TestCase):
    def setUp(self):
        self.miraidon = Pokemon(1, 1008, "miraidon")
        self.kyogre = Pokemon(2, 382, "kyogre")
        self.calyrex = Pokemon(3, 898, "calyrex-ice")
        self.indeedee = Pokemon(4, 876, "indeedee-female")
        self.indeedee_male = Pokemon(5, 876, "indeedee-male")
        self.unknown = Pokemon(6, 460, "abomasnow")
        self.support = tuple(Pokemon(i, i, f"support-{i}") for i in range(11, 17))
        self.rosters = [
            Roster(1, 1, date(2026, 4, 1), "I", (self.miraidon, self.indeedee, *self.support[:4])),
            Roster(2, 1, date(2026, 4, 1), "I", (self.kyogre, self.calyrex, *self.support[2:])),
        ]
        self.baselines = CompletionBaselines(self.rosters)
        allowed = {pokemon.name for pokemon in self.baselines.usage}
        self.vocabulary = CandidateVocabulary(self.baselines.usage, allowed)

    def test_examples_cover_every_starting_size_without_exposing_target(self):
        examples = make_examples(self.rosters, seed=42)
        self.assertEqual(len(examples), 22)
        self.assertEqual(sum(len(example.visible) == 5 for example in examples), 12)
        self.assertEqual({len(example.visible) for example in examples}, set(range(6)))
        self.assertTrue(all(example.target not in example.visible for example in examples))
        self.assertEqual(examples, make_examples(self.rosters, seed=42))

    def test_training_mix_changes_counts_and_samples_distinct_masks(self):
        examples = make_examples(self.rosters, seed=42, examples_per_size=(1, 3, 3, 1, 1, 2))
        self.assertEqual(
            Counter(len(example.visible) for example in examples),
            {0: 2, 1: 6, 2: 6, 3: 2, 4: 2, 5: 4},
        )
        self.assertEqual(len(examples), len({(frozenset(e.visible), e.target) for e in examples}))
        self.assertTrue(all(e.target not in e.visible for e in examples))

    def test_permutation_invariance_and_masks_with_unseen_alternate_form(self):
        model = MaskedTeamModel(len(self.vocabulary.forms))
        inputs = (self.miraidon, self.indeedee_male, self.kyogre)
        visible, allowed = self.vocabulary.encode(inputs)
        reversed_visible, reversed_allowed = self.vocabulary.encode(inputs[::-1])
        self.assertEqual((visible, allowed), (reversed_visible, reversed_allowed))
        self.assertFalse(allowed[self.vocabulary.indices[self.indeedee]])
        self.assertFalse(allowed[self.vocabulary.indices[self.calyrex]])
        logits = model(torch.tensor([visible]), torch.tensor([allowed]))
        self.assertTrue(torch.isneginf(logits[0, self.vocabulary.indices[self.calyrex]]))
        self.assertTrue(torch.isfinite(logits[0, self.vocabulary.indices[self.support[0]]]))

    def test_train_and_compare_count_an_unseen_holdout_target_as_a_miss(self):
        holdout = Roster(3, 2, date(2026, 4, 2), "I", (*self.support[1:], self.unknown))
        training = make_examples(self.rosters, seed=42)
        evaluation = make_examples([holdout], seed=43)
        model, history = train_model(training, evaluation, self.vocabulary, epochs=1)
        neural = NeuralRanker(model, self.vocabulary)
        self.assertEqual(len(history), 1)
        self.assertTrue(neural.rank([self.unknown]))
        scores = compare_models(neural, self.baselines, evaluation)
        five_visible = [row for row in scores if row["event"] == "All" and row["visible"] == 5]
        self.assertEqual({row["method"] for row in five_visible}, {"Co-occurrence", "PyTorch"})
        self.assertTrue(all(row["unseen"] == 1 and row["examples"] == 6 for row in five_visible))

        with_popularity = compare_models(neural, self.baselines, evaluation, include_popularity=True)
        popularity = next(
            row for row in with_popularity
            if row["method"] == "Popularity" and row["event"] == "All" and row["visible"] == 5
        )
        self.assertEqual((popularity["examples"], popularity["unseen"]), (6, 1))

    def test_macro_checkpoint_weights_sizes_equally_and_stops_on_plateau(self):
        examples = make_examples(self.rosters, seed=42)

        def only_first_size_hits(model, dataset):
            for visible, _, target in zip(*dataset.tensors):
                yield [] if visible.any() else [target.item()]

        with patch(
            "Machine_Learning.pytorch_recommender.predicted_orders", side_effect=only_first_size_hits
        ):
            model, history = train_model(
                examples, examples, self.vocabulary, epochs=5, embedding_dim=16,
                learning_rate=0.0015, checkpoint="mean_by_size", patience=1,
            )
        self.assertEqual(model.embedding.embedding_dim, 16)
        self.assertEqual(len(history), 2)
        self.assertAlmostEqual(history[0]["validation_hit_at_5"], 1 / 6)
