"""Train and compare a set-based Pokémon roster completion model."""

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from itertools import combinations
from math import comb
from random import Random

import torch
from torch import nn
from torch.nn import functional as F
from torch.utils.data import DataLoader, TensorDataset

from Machine_Learning.recommender_baseline import (
    TEAM_SIZE,
    TOP_K,
    CompletionMetrics,
    Pokemon,
    leave_one_out,
)
from Machine_Learning.team_generator import eligible_additions


@dataclass(frozen=True)
class CompletionExample:
    event_id: int
    visible: tuple[Pokemon, ...]
    target: Pokemon


def make_examples(rosters, seed, *, examples_per_size=None):
    """Cover starts of size zero through five after the tournaments are split."""
    if examples_per_size is not None and (
        len(examples_per_size) != TEAM_SIZE
        or any(
            not 1 <= count <= TEAM_SIZE * comb(TEAM_SIZE - 1, size)
            for size, count in enumerate(examples_per_size)
        )
    ):
        raise ValueError("Provide six example counts within the number of distinct masks per size.")

    rng = Random(seed)
    mix_rng = Random(seed)
    examples = []
    for roster in rosters:
        shuffled = rng.sample(roster.pokemon, TEAM_SIZE)
        for size, count in enumerate(examples_per_size or (1, 1, 1, 1, 1, 6)):
            if size == TEAM_SIZE - 1 and count == TEAM_SIZE:
                selected = leave_one_out(roster)
            elif count == 1:
                selected = [(tuple(shuffled[:size]), shuffled[size])]
            else:
                # Sample distinct (visible subset, hidden target) pairs without replacement.
                choices = [
                    (visible, target)
                    for target in roster.pokemon
                    for visible in combinations((p for p in roster.pokemon if p != target), size)
                ]
                selected = mix_rng.sample(choices, count)
            examples.extend(
                CompletionExample(roster.event_id, visible, target) for visible, target in selected
            )
    return examples


class CandidateVocabulary:
    def __init__(self, training_forms, eligible_forms):
        self.eligible_forms = eligible_forms
        self.forms = tuple(sorted(
            (pokemon for pokemon in training_forms if pokemon.name in eligible_forms),
            key=lambda pokemon: pokemon.name,
        ))
        self.indices = {pokemon: index for index, pokemon in enumerate(self.forms)}

    def encode(self, partial):
        # Embedding index zero is reserved for padded and unseen inputs.
        visible = sorted(self.indices[pokemon] + 1 for pokemon in partial if pokemon in self.indices)
        padded = visible + [0] * (TEAM_SIZE - 1 - len(visible))
        allowed = eligible_additions(self.forms, partial, self.eligible_forms)
        allowed_set = set(allowed)
        return padded, [pokemon in allowed_set for pokemon in self.forms]

    def tensor_dataset(self, examples, *, training=False):
        inputs, masks, targets = [], [], []
        for example in examples:
            visible, allowed = self.encode(example.visible)
            target = self.indices.get(example.target, -1)
            if training and (target < 0 or not allowed[target]):
                continue
            inputs.append(visible)
            masks.append(allowed)
            targets.append(target)
        if not inputs:
            raise ValueError("There are no usable completion examples.")
        return TensorDataset(
            torch.tensor(inputs, dtype=torch.long),
            torch.tensor(masks, dtype=torch.bool),
            torch.tensor(targets, dtype=torch.long),
        )


class MaskedTeamModel(nn.Module):
    def __init__(self, candidate_count, embedding_dim=32):
        super().__init__()
        self.embedding = nn.Embedding(candidate_count + 1, embedding_dim, padding_idx=0)
        self.empty_team = nn.Parameter(torch.zeros(embedding_dim))
        self.context = nn.Sequential(
            nn.Linear(embedding_dim + 1, 2 * embedding_dim),
            nn.ReLU(),
            nn.Linear(2 * embedding_dim, embedding_dim),
        )
        self.bias = nn.Parameter(torch.zeros(candidate_count))

    def forward(self, visible, allowed):
        known = visible.ne(0).sum(dim=1, keepdim=True)
        pooled = self.embedding(visible).sum(dim=1) / known.clamp(min=1)
        pooled = torch.where(known > 0, pooled, self.empty_team)
        context = self.context(torch.cat((pooled, known / (TEAM_SIZE - 1)), dim=1))
        logits = context @ self.embedding.weight[1:].T + self.bias
        return logits.masked_fill(~allowed, -torch.inf)


@torch.inference_mode()
def predicted_orders(model, dataset, batch_size=256):
    model.eval()
    for visible, allowed, _ in DataLoader(dataset, batch_size=batch_size):
        scores = model(visible, allowed)
        for order, mask in zip(scores.argsort(dim=1, descending=True, stable=True), allowed):
            yield order[mask[order]].tolist()


def train_model(
    train_examples, validation_examples, vocabulary, *, epochs=20, seed=42,
    embedding_dim=32, learning_rate=0.003, checkpoint="five_visible", patience=None,
):
    """Keep the best validation checkpoint and optionally stop after a plateau."""
    if epochs < 1 or embedding_dim < 1 or learning_rate <= 0:
        raise ValueError("Epochs, embedding size, and learning rate must be positive.")
    if patience is not None and patience < 1:
        raise ValueError("Early-stopping patience must be positive.")
    if checkpoint not in ("five_visible", "mean_by_size"):
        raise ValueError("Checkpoint must use five visible Pokémon or the mean by starting size.")

    torch.manual_seed(seed)
    model = MaskedTeamModel(len(vocabulary.forms), embedding_dim=embedding_dim)
    train = vocabulary.tensor_dataset(train_examples, training=True)
    scored_examples = [
        example for example in validation_examples
        if checkpoint == "mean_by_size" or len(example.visible) == TEAM_SIZE - 1
    ]
    validation = vocabulary.tensor_dataset(scored_examples)
    target_indices = validation.tensors[2].tolist()
    validation_sizes = [len(example.visible) for example in scored_examples]
    loader = DataLoader(
        train, batch_size=256, shuffle=True, generator=torch.Generator().manual_seed(seed)
    )
    optimizer = torch.optim.AdamW(model.parameters(), lr=learning_rate)
    best_hit_at_5 = -1.0
    best_epoch = 0
    history = []

    for epoch in range(1, epochs + 1):
        model.train()
        loss_sum = 0.0
        for visible, allowed, target in loader:
            optimizer.zero_grad()
            loss = F.cross_entropy(model(visible, allowed), target)
            loss.backward()
            optimizer.step()
            loss_sum += loss.item() * len(target)

        hits_by_size = defaultdict(list)
        for size, target, order in zip(validation_sizes, target_indices, predicted_orders(model, validation)):
            hits_by_size[size].append(target in order[:TOP_K])
        hit_at_5 = sum(sum(hits) / len(hits) for hits in hits_by_size.values()) / len(hits_by_size)
        history.append({
            "epoch": epoch, "train_loss": loss_sum / len(train), "validation_hit_at_5": hit_at_5
        })
        if hit_at_5 > best_hit_at_5:
            best_hit_at_5 = hit_at_5
            best_epoch = epoch
            best_state = deepcopy(model.state_dict())
        if patience is not None and epoch - best_epoch >= patience:
            break

    model.load_state_dict(best_state)
    return model.eval(), history


class NeuralRanker:
    def __init__(self, model, vocabulary):
        self.model = model.eval()
        self.vocabulary = vocabulary

    @torch.inference_mode()
    def rank(self, partial):
        visible, allowed = self.vocabulary.encode(partial)
        mask = torch.tensor(allowed)
        scores = self.model(torch.tensor([visible]), mask.unsqueeze(0))[0]
        order = scores.argsort(descending=True, stable=True)
        return [self.vocabulary.forms[index] for index in order[mask[order]].tolist()]


def compare_models(neural, baselines, examples, *, include_popularity=False):
    """Evaluate scorers with the same legality and unseen-target handling."""
    vocabulary = neural.vocabulary
    dataset = vocabulary.tensor_dataset(examples)
    totals = defaultdict(CompletionMetrics)
    for example, predicted in zip(examples, predicted_orders(neural.model, dataset)):
        visible = example.visible
        baseline = eligible_additions(
            baselines.rank(visible, cooccurrence=True), visible, vocabulary.eligible_forms
        )
        rankings = [
            ("Co-occurrence", baseline),
            ("PyTorch", [vocabulary.forms[index] for index in predicted]),
        ]
        if include_popularity:
            rankings.append((
                "Popularity",
                eligible_additions(baselines.rank(visible), visible, vocabulary.eligible_forms),
            ))
        for name, ranking in rankings:
            totals[example.event_id, len(visible), name].record(example.target, ranking, vocabulary.indices)
            totals["All", len(visible), name].record(example.target, ranking, vocabulary.indices)

    return [
        {
            "event": event,
            "visible": size,
            "method": method,
            "examples": metrics.examples,
            "unseen": metrics.unseen,
            "hit_at_5": metrics.hits / metrics.examples,
            "mrr": metrics.reciprocal_ranks / metrics.examples,
        }
        for (event, size, method), metrics in totals.items()
    ]
