"""Generate, build, and rerank complete Regulation I teams."""

from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass

import pandas as pd
from xgboost import XGBRanker

from Fetch_Data.normalization import slug
from Fetch_Data.pokemon_table import get_connection
from Machine_Learning.historical_builds import BuildLock, BuildOption
from Machine_Learning.recommender_baseline import ROOT, TEAM_SIZE


def add_features(features, pokemon, item, ability, tera, moves):
    """Match the full multi-hot feature names used by team_ranker.ipynb."""
    features.add(f"pokemon={pokemon}")
    for attribute, value in (("item", item), ("ability", ability), ("tera", tera)):
        if value is not None:
            features.add(f"{attribute}:{pokemon}={value}")
    features.update(f"move:{pokemon}={move}" for move in moves if move is not None)


def feature_frame(teams, columns=None):
    rows = [dict.fromkeys(features, 1) for features in teams]
    frame = pd.DataFrame(rows)
    if columns is not None:
        frame = frame.reindex(columns=columns, fill_value=0)
    return frame.fillna(0).astype("uint8")


class FullBuildRanker:
    def __init__(self, model, feature_columns, training_teams):
        self.model = model
        self.feature_columns = feature_columns
        self.training_teams = training_teams

    @classmethod
    def from_database(cls, event_ids):
        """Refit the ranker's verified parameters on the specified development events."""
        source_query = (ROOT / "analysis" / "all_teams_reg_combined.sql").read_text()
        source_query = source_query.strip().removesuffix(";").replace(":regulation", "%(regulation)s")
        query = f"""
            SELECT team_id, event_id, placement, event_size, pokemon_name,
                   item_name, ability_name, tera_type, move_name
            FROM ({source_query}) AS historical
            WHERE event_id = ANY(%(event_ids)s)
              AND source = 'limitless_vgc'
              AND source_metadata->>'coverage_scope' = 'full_standings'
            ORDER BY event_id, team_id
        """
        teams = defaultdict(set)
        outcomes = {}
        with closing(get_connection()) as connection:
            connection.set_session(readonly=True)
            with connection.cursor() as cursor:
                cursor.execute(query, {"regulation": "I", "event_ids": sorted(set(event_ids))})
                for team_id, event_id, place, size, pokemon, item, ability, tera, move in cursor:
                    add_features(teams[team_id], pokemon, item, ability, tera, (move,))
                    outcomes[team_id] = (event_id, 1 - (place - 1) / (size - 1))

        if len({event_id for event_id, _ in outcomes.values()}) < 2:
            raise ValueError("The ranker needs development teams from at least two tournaments.")
        qid, target = zip(*(outcomes[team_id] for team_id in teams))
        columns = sorted(set().union(*teams.values()))
        features = feature_frame(teams.values(), columns)
        # Parameters from the verified Regulation I fit. This prototype does not retune them.
        model = XGBRanker(
            objective="rank:ndcg", tree_method="hist", ndcg_exp_gain=False, random_state=42,
            n_estimators=300, max_depth=5, learning_rate=0.05, min_child_weight=1, n_jobs=4,
        )
        model.fit(features, target, qid=qid)
        return cls(model, columns, len(teams))

    def score(self, built_teams):
        features = []
        for team in built_teams:
            active = set()
            for option in team:
                build = option.build
                add_features(
                    active, build.pokemon.name, build.item, build.ability, build.tera_type, build.moves
                )
            features.append(active)
        return self.model.predict(feature_frame(features, self.feature_columns))


@dataclass(frozen=True)
class TeamLock:
    pokemon: str
    item: str | None = None
    moves: tuple[str, ...] = ()

    def build_lock(self):
        if isinstance(self.moves, str):
            raise ValueError(f"Supply moves for {self.pokemon} as a list of up to four names.")
        moves = tuple(slug(move) for move in self.moves)
        if len(moves) > 4 or None in moves or len(set(moves)) != len(moves):
            raise ValueError(f"Supply up to four distinct moves for {self.pokemon}.")
        return BuildLock(slug(self.item), frozenset(moves))


@dataclass(frozen=True)
class RankedTeam:
    score: float
    builds: tuple[BuildOption, ...]


def recommend_teams(generator, library, teammate_support, ranker, locks, *, candidates=30, top_n=5, seed=42):
    """Generate neural candidates, apply build locks, and score the feasible teams."""
    if not 1 <= top_n <= candidates:
        raise ValueError("Choose at least one result and a candidate pool at least as large.")
    names = [lock.pokemon for lock in locks]
    selected = generator.resolve_locked(names, allow_complete=True)
    constraints = {pokemon.form_id: lock.build_lock() for pokemon, lock in zip(selected, locks)}
    items = [constraint.item for constraint in constraints.values() if constraint.item is not None]
    if len(items) != len(set(items)):
        raise ValueError("Two locked Pokémon cannot hold the same item.")
    for pokemon in selected:
        if not library.options_for(pokemon, constraints[pokemon.form_id]):
            raise ValueError(f"No historical complete set matches the locks for {pokemon.name}.")

    rosters = [selected] if len(selected) == TEAM_SIZE else generator.generate(
        names, count=candidates, seed=seed
    )
    built_teams = []
    rejected = Counter()
    for roster in rosters:
        support = teammate_support.weighted_support(teammate_support.evidence(roster), 30.0, 1.0)
        try:
            built_teams.append(library.assign(roster, context_support=support, locks=constraints))
        except ValueError as error:
            rejected[str(error)] += 1

    if not built_teams:
        reason, _ = rejected.most_common(1)[0]
        raise ValueError(f"No generated roster could satisfy the build locks and Item Clause. {reason}")
    ranked = sorted(
        (RankedTeam(float(score), builds) for score, builds in zip(ranker.score(built_teams), built_teams)),
        key=lambda team: team.score, reverse=True,
    )
    return ranked[:top_n], len(rosters), rejected
