-- When each persona's shelf was last rotated (or built), for scheduled rotation.
-- Reversible with: DROP TABLE shelf_rotations;
CREATE TABLE shelf_rotations (
    persona         TEXT PRIMARY KEY REFERENCES personas ON DELETE CASCADE,
    last_rotated_at TEXT NOT NULL
);
