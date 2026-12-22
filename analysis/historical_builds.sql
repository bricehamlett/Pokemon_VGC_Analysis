-- Read intact, four-move builds from the requested official Regulation I events.
SELECT t.team_id, p.pk_id, p.poke_dex, p.pokemon_name,
       i.item_name, a.ability_name, tera.type_name,
       array_agg(m.move_name ORDER BY m.move_name) AS moves
FROM training_team_entries t
JOIN events e ON e.event_id = t.event_id
JOIN team_pokemon tp ON tp.team_id = t.team_id
JOIN pokemon p ON p.pk_id = tp.pk_id
JOIN items i ON i.item_id = tp.item_id
JOIN abilities a ON a.ability_id = tp.ability_id
JOIN type_lookup tera ON tera.type_id = tp.tera_type
JOIN team_pokemon_moves tpm ON tpm.team_pokemon_id = tp.team_pokemon_id
JOIN moves m ON m.move_id = tpm.move_id
WHERE t.event_id = ANY(%(event_ids)s)
  AND e.regulation = 'I'
  AND e.source = 'limitless_vgc'
  AND e.source_metadata->>'coverage_scope' = 'full_standings'
  AND t.sheet_status = 'complete'
GROUP BY t.team_id, tp.slot, p.pk_id, i.item_name, a.ability_name, tera.type_name
HAVING count(*) = 4 AND count(DISTINCT m.move_name) = 4
ORDER BY t.team_id, tp.slot;
