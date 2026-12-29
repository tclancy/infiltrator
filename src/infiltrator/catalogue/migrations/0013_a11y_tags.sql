-- Human-curated accessibility tags per game family. Survives library rescan.
-- allowed = 1 confirms the game fits the tag; allowed = 0 overrides a DAT heuristic.
-- Reversible with: DROP TABLE a11y_tags;
CREATE TABLE a11y_tags (
    family     TEXT NOT NULL,
    tag        TEXT NOT NULL,
    allowed    INTEGER NOT NULL DEFAULT 1 CHECK (allowed IN (0, 1)),
    note       TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (family, tag)
);
