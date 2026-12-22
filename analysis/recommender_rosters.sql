-- Same training cohort as the ranker, at one row per roster slot.
SELECT t.team_id, e.event_id, e.event_date, e.regulation,
       tp.slot, p.pk_id, p.poke_dex, p.pokemon_name
FROM training_team_entries t
JOIN events e ON t.event_id = e.event_id
JOIN team_pokemon tp ON t.team_id = tp.team_id
JOIN pokemon p ON tp.pk_id = p.pk_id
WHERE e.regulation = %(regulation)s
  AND e.source = 'limitless_vgc'
  AND e.source_metadata->>'coverage_scope' = 'full_standings'
ORDER BY e.event_date, e.event_id, t.team_id, tp.slot;
