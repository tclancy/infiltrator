-- How big each set is, and which BIOS set it needs: what a shelf of it would
-- cost the TV. Both are derived from the library and that emulator's DAT by
-- the same sync that writes the row, so they are never kept by hand; games is
-- regenerated on every sync. Nullable: rows written before this have no size
-- until the next sieve or `rescan`, and an unknown size costs nothing.
ALTER TABLE games ADD COLUMN size_bytes INTEGER;
ALTER TABLE games ADD COLUMN bios_set TEXT;
