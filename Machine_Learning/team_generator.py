"""Generate Regulation I species rosters with the co-occurrence baseline."""

import argparse
from contextlib import closing
from random import Random

from Fetch_Data.normalization import canonical_species, slug
from Fetch_Data.pokemon_table import get_connection
from Machine_Learning.recommender_baseline import (
    ROOT,
    TEAM_SIZE,
    CompletionBaselines,
    Pokemon,
    load_rosters,
    split_by_date,
)


# Regulation I Restricted Special Pokémon, by National Pokédex ID.
# https://sv-news.pokemon.co.jp/en/page/444.html
RESTRICTED_SPECIES = frozenset({
    150, 249, 250, 382, 383, 384, 483, 484, 487, 643, 644, 646,
    789, 790, 791, 792, 800, 888, 889, 890, 898, 1007, 1008, 1024,
})
RESTRICTED_LIMIT = 2
SAMPLING_POOL_SIZE = 12


def load_eligible_forms():
    rules_path = ROOT / "Machine_Learning" / "rules" / "regulation_i_forms.txt"
    return frozenset(
        line for line in rules_path.read_text().splitlines() if line and not line.startswith("#")
    )


def eligible_additions(candidates, partial, eligible_forms, *, reserve_restricted_slots=False):
    selected = {pokemon.species_id for pokemon in partial}
    restricted = len(selected & RESTRICTED_SPECIES)
    # If every remaining slot is reserved, the next pick must be restricted.
    restricted_required = (
        reserve_restricted_slots and TEAM_SIZE - len(partial) <= RESTRICTED_LIMIT - restricted
    )
    return [
        pokemon for pokemon in candidates
        if pokemon.name in eligible_forms and pokemon.species_id not in selected
        and (restricted < RESTRICTED_LIMIT or pokemon.species_id not in RESTRICTED_SPECIES)
        and (not restricted_required or pokemon.species_id in RESTRICTED_SPECIES)
    ]


class TeamGenerator:
    def __init__(self, baselines, catalog, eligible_forms, *, ranker=None):
        self.baselines = baselines
        self.catalog = {pokemon.name: pokemon for pokemon in catalog}
        self.eligible_forms = eligible_forms
        self.ranker = ranker

    @classmethod
    def from_database(cls, *, baselines=None, ranker=None):
        if baselines is None:
            train, _, _ = split_by_date(load_rosters("I"))
            baselines = CompletionBaselines(train)
        with closing(get_connection()) as connection:
            # A supplied scorer can come from a notebook that has already loaded the data.
            connection.set_session(readonly=True)
            with connection.cursor() as cursor:
                cursor.execute("SELECT pk_id, poke_dex, pokemon_name FROM pokemon")
                catalog = [Pokemon(*row) for row in cursor]
        return cls(baselines, catalog, load_eligible_forms(), ranker=ranker)

    def resolve_locked(self, names, *, allow_complete=False):
        """Resolve form names and check the constraints for a starting roster."""
        limit = TEAM_SIZE if allow_complete else TEAM_SIZE - 1
        if len(names) > limit:
            raise ValueError("Supply at most six Pokémon." if allow_complete else "Supply zero to five Pokémon to lock.")

        locked = []
        for name in names:
            pokemon = self.catalog.get(slug(name)) or self.catalog.get(canonical_species(name))
            if pokemon is None:
                raise ValueError(f"Unknown Pokémon form: {name}. Use its canonical form name.")
            if pokemon.name not in self.eligible_forms:
                raise ValueError(f"{pokemon.name} is ineligible in Regulation I.")
            locked.append(pokemon)
        if len({pokemon.species_id for pokemon in locked}) != len(locked):
            raise ValueError("The starting roster contains duplicate species.")
        restricted = sum(pokemon.species_id in RESTRICTED_SPECIES for pokemon in locked)
        if restricted > RESTRICTED_LIMIT:
            raise ValueError("Regulation I allows at most two restricted Pokémon.")
        if TEAM_SIZE - len(locked) < RESTRICTED_LIMIT - restricted:
            raise ValueError("The locked Pokémon leave too few open slots for two restricted Pokémon.")
        return locked

    def rank_additions(self, partial):
        """Apply regulation eligibility to the scorer's ranked next picks."""
        candidates = (
            self.baselines.rank(partial, cooccurrence=True) if self.ranker is None
            else self.ranker(partial)
        )
        return eligible_additions(
            candidates, partial, self.eligible_forms, reserve_restricted_slots=True
        )

    def generate(self, locked_names=(), *, count=5, seed=42):
        """Return unique rosters with two restricted Pokémon, preserving locks."""
        if count < 1:
            raise ValueError("Request at least one team.")
        locked = self.resolve_locked(locked_names)
        rng = Random(seed)
        teams = []
        seen = set()

        # Bound retries if sampling keeps returning teams already seen.
        for _ in range(20 * count):
            partial = locked.copy()
            while len(partial) < TEAM_SIZE:
                candidates = self.rank_additions(partial)[:SAMPLING_POOL_SIZE]
                if not candidates:
                    break
                weights = [1 / rank for rank in range(1, len(candidates) + 1)]
                partial.append(rng.choices(candidates, weights=weights, k=1)[0])

            if len(partial) == TEAM_SIZE:
                key = frozenset(pokemon.form_id for pokemon in partial)
                if key not in seen:
                    seen.add(key)
                    teams.append(tuple(partial))
                    if len(teams) == count:
                        break

        if not teams:
            raise ValueError("The candidate pool cannot complete this roster with two restricted Pokémon.")
        return teams


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", nargs="*", default=[], metavar="POKEMON")
    parser.add_argument("--teams", type=int, default=5, help="Number of distinct rosters requested.")
    parser.add_argument("--seed", type=int, default=42, help="Random seed for repeatable sampling.")
    args = parser.parse_args(argv)
    try:
        generator = TeamGenerator.from_database()
        teams = generator.generate(args.lock, count=args.teams, seed=args.seed)
    except ValueError as error:
        parser.error(str(error))

    print(f"Regulation I | generated {len(teams)} of {args.teams} requested species rosters")
    for index, team in enumerate(teams, start=1):
        print(f"{index}. " + ", ".join(pokemon.name for pokemon in team))


if __name__ == "__main__":
    main()
