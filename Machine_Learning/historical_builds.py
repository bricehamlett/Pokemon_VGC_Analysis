"""Assign intact historical Regulation I builds under Item Clause."""

from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from math import log

from dotenv import load_dotenv

from Fetch_Data.pokemon_table import get_connection
from Machine_Learning.recommender_baseline import ROOT, TEAM_SIZE, Pokemon
from Machine_Learning.team_generator import RESTRICTED_SPECIES


FORM_ITEMS = {
    "zacian-crowned": "rusted-sword",
    "zamazenta-crowned": "rusted-shield",
    "dialga-origin": "adamant-crystal",
    "palkia-origin": "lustrous-globe",
    "giratina-origin": "griseous-core",
    "ogerpon-cornerstone-mask": "cornerstone-mask",
    "ogerpon-hearthflame-mask": "hearthflame-mask",
    "ogerpon-wellspring-mask": "wellspring-mask",
}


@dataclass(frozen=True)
class Build:
    pokemon: Pokemon
    item: str
    ability: str
    tera_type: str
    moves: tuple[str, ...]

    def is_complete(self):
        required_item = FORM_ITEMS.get(self.pokemon.name)
        return (
            bool(self.item and self.ability and self.tera_type)
            and len(self.moves) == len(set(self.moves)) == 4 and all(self.moves)
            and (required_item is None or self.item == required_item)
        )


@dataclass(frozen=True)
class HistoricalBuild:
    team_id: int
    build: Build


@dataclass(frozen=True)
class BuildOption:
    build: Build
    observations: int
    example_team_id: int


@dataclass(frozen=True)
class BuildLock:
    item: str | None = None
    moves: frozenset[str] = frozenset()

    def matches(self, build):
        return (self.item is None or self.item == build.item) and self.moves.issubset(build.moves)


def load_builds(event_ids):
    """Read complete observations, scoped to explicit tournament IDs."""
    event_ids = sorted(set(event_ids))
    if not event_ids:
        raise ValueError("At least one historical tournament is required.")
    load_dotenv(ROOT / "Fetch_Data" / ".env")
    query = (ROOT / "analysis" / "historical_builds.sql").read_text()
    with closing(get_connection()) as connection:
        connection.set_session(readonly=True)
        with connection.cursor() as cursor:
            cursor.execute(query, {"event_ids": event_ids})
            rows = []
            for team_id, form_id, dex, name, item, ability, tera_type, moves in cursor:
                build = Build(Pokemon(form_id, dex, name), item, ability, tera_type, tuple(moves))
                if build.is_complete():
                    rows.append(HistoricalBuild(team_id, build))
    return rows


class BuildLibrary:
    def __init__(self, observations):
        counts = Counter()
        source_teams = {}
        for row in observations:
            if row.build.is_complete():
                counts[row.build] += 1
                source_teams.setdefault(row.build, row.team_id)

        self.by_form = defaultdict(list)
        for build, count in counts.items():
            self.by_form[build.pokemon.form_id].append(BuildOption(build, count, source_teams[build]))
        for options in self.by_form.values():
            options.sort(key=lambda option: (
                -option.observations, option.build.item, option.build.ability,
                option.build.tera_type, option.build.moves,
            ))

    def options_for(self, pokemon, lock=None):
        options = self.by_form.get(pokemon.form_id, ())
        return options if lock is None else [option for option in options if lock.matches(option.build)]

    def assign(self, roster, *, context_support=None, locks=None):
        """Maximize support for intact sets while assigning each item at most once."""
        if len(roster) != TEAM_SIZE or len({pokemon.species_id for pokemon in roster}) != TEAM_SIZE:
            raise ValueError("Provide a roster of six distinct Pokémon species.")
        locks = {} if locks is None else locks
        options_by_slot = [self.options_for(pokemon, locks.get(pokemon.form_id)) for pokemon in roster]
        missing = [pokemon.name for pokemon, options in zip(roster, options_by_slot) if not options]
        if missing:
            detail = " matching the build locks" if locks else ""
            raise ValueError(f"No complete historical build{detail} for: " + ", ".join(missing))

        context_support = {} if context_support is None else context_support
        by_item = defaultdict(dict)
        for slot, options in enumerate(options_by_slot):
            for option in options:
                score = log(option.observations + context_support.get(option.build, 0.0))
                # Keep the best intact set for each slot/item pair before enforcing Item Clause.
                slot_options = by_item[option.build.item]
                if slot not in slot_options or score > slot_options[slot][0]:
                    slot_options[slot] = (score, option)

        # The bit mask identifies filled roster slots. Processing each item once enforces Item Clause.
        states = {0: (0.0, (None,) * TEAM_SIZE)}
        for item in sorted(by_item):
            next_states = states.copy()
            for used, (score, builds) in states.items():
                for slot, (build_score, option) in by_item[item].items():
                    bit = 1 << slot
                    if used & bit:
                        continue
                    target = used | bit
                    candidate_score = score + build_score
                    if target not in next_states or candidate_score > next_states[target][0]:
                        next_states[target] = (
                            candidate_score, builds[:slot] + (option,) + builds[slot + 1 :]
                        )
            states = next_states

        complete = (1 << TEAM_SIZE) - 1
        if complete not in states:
            raise ValueError("No six-build assignment can satisfy Item Clause for this roster.")
        return states[complete][1]


def roster_context(pokemon):
    forms = {member.form_id for member in pokemon}
    restricted = {member.form_id for member in pokemon if member.species_id in RESTRICTED_SPECIES}
    return forms, restricted


class TeammateBuildSupport:
    def __init__(self, observations, training_rosters):
        contexts = {roster.team_id: roster_context(roster.pokemon) for roster in training_rosters}
        self.by_form = defaultdict(list)
        for row in observations:
            if row.team_id not in contexts:
                raise ValueError(f"Build observation is outside the training roster set: {row.team_id}.")
            forms, restricted = contexts[row.team_id]
            self.by_form[row.build.pokemon.form_id].append((row.build, forms, restricted))

    def evidence(self, roster):
        """Sum teammate overlap and exact restricted-pair evidence for each build."""
        forms, restricted = roster_context(roster)
        teammate_support = Counter()
        pair_support = Counter()
        for form_id in forms:
            teammates = forms - {form_id}
            for build, historical_forms, historical_pair in self.by_form.get(form_id, ()):
                shared = len(teammates & historical_forms)
                if shared:
                    similarity = (shared / (TEAM_SIZE - 1)) ** 2
                    teammate_support[build] += similarity
                    if len(restricted) == 2 and restricted == historical_pair:
                        pair_support[build] += similarity
        return teammate_support, pair_support

    @staticmethod
    def weighted_support(evidence, teammate_weight, pair_bonus):
        teammate_support, pair_support = evidence
        return {
            build: teammate_weight * (overlap + pair_bonus * pair_support[build])
            for build, overlap in teammate_support.items()
        }
