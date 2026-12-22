"""Benchmark species-only roster completion on official tournament data."""

from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from itertools import groupby
from pathlib import Path

from dotenv import load_dotenv

from Fetch_Data.pokemon_table import get_connection


ROOT = Path(__file__).resolve().parents[1]
TEAM_SIZE = 6
TOP_K = 5


@dataclass(frozen=True)
class Pokemon:
    form_id: int
    species_id: int
    name: str


@dataclass(frozen=True)
class Roster:
    team_id: int
    event_id: int
    event_date: date
    regulation: str
    pokemon: tuple[Pokemon, ...]


def load_rosters(regulation="I"):
    """Read one roster per entrant, with form and National Pokédex IDs."""
    load_dotenv(ROOT / "Fetch_Data" / ".env")
    query = (ROOT / "analysis" / "recommender_rosters.sql").read_text()
    with closing(get_connection()) as connection:
        connection.set_session(readonly=True)
        with connection.cursor() as cursor:
            cursor.execute(query, {"regulation": regulation})
            return collect_rosters(cursor)


def collect_rosters(rows):
    rosters = []
    for team_id, records in groupby(rows, key=lambda row: row[0]):
        team_rows = list(records)
        _, event_id, event_date, regulation, *_ = team_rows[0]
        pokemon = tuple(Pokemon(*row[5:]) for row in team_rows)
        if len(pokemon) != TEAM_SIZE or len({p.species_id for p in pokemon}) != TEAM_SIZE:
            raise ValueError(f"Team {team_id} does not have six distinct species.")
        rosters.append(Roster(team_id, event_id, event_date, regulation, pokemon))
    return rosters


def split_by_date(rosters):
    """Keep all events on the same date in the same chronological split."""
    days = sorted({roster.event_date for roster in rosters})
    if len(days) < 3:
        raise ValueError("At least three tournament dates are needed for train, validation, and test.")

    train_end = max(1, min(int(len(days) * 0.65), len(days) - 2))
    validation_end = max(train_end + 1, min(int(len(days) * 0.80), len(days) - 1))
    first_validation = days[train_end]
    first_test = days[validation_end]

    train = [roster for roster in rosters if roster.event_date < first_validation]
    validation = [
        roster for roster in rosters if first_validation <= roster.event_date < first_test
    ]
    test = [roster for roster in rosters if roster.event_date >= first_test]
    return train, validation, test


def leave_one_out(roster):
    for index, target in enumerate(roster.pokemon):
        yield roster.pokemon[:index] + roster.pokemon[index + 1 :], target


class CompletionBaselines:
    def __init__(self, training_rosters, smoothing=5.0):
        if not training_rosters or smoothing <= 0:
            raise ValueError("Baselines require training rosters and positive smoothing.")
        self.smoothing = smoothing
        self.usage = Counter()
        self.partners = defaultdict(Counter)
        for roster in training_rosters:
            self.usage.update(roster.pokemon)
            for seed in roster.pokemon:
                self.partners[seed].update(p for p in roster.pokemon if p != seed)
        self.popularity = {
            pokemon: count / len(training_rosters) for pokemon, count in self.usage.items()
        }
        self.popularity_order = sorted(
            self.popularity, key=lambda pokemon: (-self.popularity[pokemon], pokemon.name)
        )

    def rank(self, visible, *, cooccurrence=False):
        """Rank observed forms, excluding species already on the partial roster."""
        selected_species = {pokemon.species_id for pokemon in visible}
        candidates = [
            pokemon for pokemon in self.popularity_order if pokemon.species_id not in selected_species
        ]
        known_seeds = [seed for seed in visible if seed in self.usage]
        if not cooccurrence or not known_seeds:
            return candidates

        seed_counts = [
            (self.partners[seed], self.usage[seed] + self.smoothing) for seed in known_seeds
        ]

        def conditional_score(candidate):
            # Shrink each conditional frequency toward the candidate's overall usage.
            prior = self.smoothing * self.popularity[candidate]
            return sum(
                (partner_counts[candidate] + prior) / denominator
                for partner_counts, denominator in seed_counts
            ) / len(seed_counts)

        # Preserve popularity order as the tie-break for equal conditional scores.
        return sorted(candidates, key=conditional_score, reverse=True)


@dataclass
class CompletionMetrics:
    examples: int = 0
    unseen: int = 0
    hits: int = 0
    reciprocal_ranks: float = 0.0

    def record(self, target, ranking, training_forms):
        self.examples += 1
        if target not in training_forms:
            self.unseen += 1
            return
        try:
            rank = ranking.index(target) + 1
        except ValueError:
            return
        self.hits += rank <= TOP_K
        self.reciprocal_ranks += 1 / rank


def evaluate(rosters, baselines):
    """Report per-event and pooled scores, counting unseen targets as misses."""
    event_scores = defaultdict(CompletionMetrics)
    overall_scores = defaultdict(CompletionMetrics)
    for roster in rosters:
        for visible, target in leave_one_out(roster):
            for method, cooccurrence in (("Popularity", False), ("Co-occurrence", True)):
                ranking = baselines.rank(visible, cooccurrence=cooccurrence)
                event_scores[roster.event_date, roster.event_id, method].record(
                    target, ranking, baselines.usage
                )
                overall_scores[method].record(target, ranking, baselines.usage)
    return dict(sorted(event_scores.items())), dict(overall_scores)


def print_scores(event_scores, overall_scores):
    print(f"{'Event':<20} {'Baseline':<14} {'Examples':>9} {'Unseen':>8} {'Hit@5':>8} {'MRR':>8}")
    lines = [(f"{day} / {event}", method, scores)
             for (day, event, method), scores in event_scores.items()]
    lines.extend(("Overall", method, scores) for method, scores in overall_scores.items())
    for label, method, scores in lines:
        print(
            f"{label:<20} {method:<14} {scores.examples:>9,} {scores.unseen:>8,}"
            f" {scores.hits / scores.examples:>8.1%} {scores.reciprocal_ranks / scores.examples:>8.4f}"
        )


def run_benchmark(regulation="I"):
    rosters = load_rosters(regulation)
    train, validation, test = split_by_date(rosters)
    baselines = CompletionBaselines(train)
    print(f"Regulation {regulation}: {len(rosters):,} rosters, {len(baselines.usage)} training forms")
    for label, split in (("Train", train), ("Validation", validation), ("Test", test)):
        events = {roster.event_id for roster in split}
        dates = [roster.event_date for roster in split]
        event_label = "event" if len(events) == 1 else "events"
        print(
            f"{label}: {len(split):,} rosters from {len(events)} {event_label}"
            f" ({min(dates)} to {max(dates)})"
        )

    for label, split in (("Validation", validation), ("Test", test)):
        print(f"\n{label} completion results")
        print_scores(*evaluate(split, baselines))


if __name__ == "__main__":
    run_benchmark()
