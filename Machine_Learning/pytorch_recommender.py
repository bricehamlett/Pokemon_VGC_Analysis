"""Train and compare a set-based Pokémon roster completion model."""

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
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


def make_examples(rosters, seed):
    """Cover starts of size zero through five after the tournaments are split."""
    rng = Random(seed)
    examples = []
    for roster in rosters:
        # One shuffled target for each smaller start, plus all six leave-one-out examples.
        shuffled = rng.sample(roster.pokemon, TEAM_SIZE)
        examples.extend(
            CompletionExample(roster.event_id, tuple(shuffled[:size]), shuffled[size])
            for size in range(TEAM_SIZE - 1)
        )
        examples.extend(
            CompletionExample(roster.event_id, visible, target)
            for visible, target in leave_one_out(roster)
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


def train_model(train_examples, validation_examples, vocabulary, *, epochs=20, seed=42):
    """Select the checkpoint by validation Hit@5 for five visible Pokémon."""
    if epochs < 1:
        raise ValueError("Train for at least one epoch.")
    torch.manual_seed(seed)
    model = MaskedTeamModel(len(vocabulary.forms))
    train = vocabulary.tensor_dataset(train_examples, training=True)
    validation = vocabulary.tensor_dataset(
        [example for example in validation_examples if len(example.visible) == TEAM_SIZE - 1]
    )
    loader = DataLoader(
        train, batch_size=256, shuffle=True, generator=torch.Generator().manual_seed(seed)
    )
    optimizer = torch.optim.AdamW(model.parameters(), lr=0.003)
    best_hit_at_5 = -1.0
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

        target_indices = validation.tensors[2].tolist()
        hits = sum(
            target in order[:TOP_K]
            for target, order in zip(target_indices, predicted_orders(model, validation))
        )
        hit_at_5 = hits / len(validation)
        history.append({
            "epoch": epoch, "train_loss": loss_sum / len(train), "validation_hit_at_5": hit_at_5
        })
        if hit_at_5 > best_hit_at_5:
            best_hit_at_5 = hit_at_5
            best_state = deepcopy(model.state_dict())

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


def compare_models(neural, baselines, examples):
    """Evaluate both scorers with the same legality and unseen-target handling."""
    vocabulary = neural.vocabulary
    dataset = vocabulary.tensor_dataset(examples)
    totals = defaultdict(CompletionMetrics)
    for example, predicted in zip(examples, predicted_orders(neural.model, dataset)):
        visible = example.visible
        baseline = eligible_additions(
            baselines.rank(visible, cooccurrence=True), visible, vocabulary.eligible_forms
        )
        rankings = (
            ("Co-occurrence", baseline),
            ("PyTorch", [vocabulary.forms[index] for index in predicted]),
        )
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
