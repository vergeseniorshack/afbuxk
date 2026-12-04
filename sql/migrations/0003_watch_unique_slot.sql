-- Deduplicate to the newest row per slot, drop tombstones, enforce one
-- enabled watch per (symbol, type, side) at the database level.
DELETE FROM watch WHERE enabled = 0;
DELETE w1 FROM watch w1
JOIN (
    SELECT symbol, type, side, MAX(id) AS keep_id
    FROM watch
    GROUP BY symbol, type, side
    HAVING COUNT(*) > 1
) d ON w1.symbol = d.symbol AND w1.type = d.type AND w1.side = d.side
AND w1.id <> d.keep_id;
ALTER TABLE watch DROP COLUMN is_deleted;
ALTER TABLE watch ADD UNIQUE KEY uk_watch_slot (symbol, type, side);
