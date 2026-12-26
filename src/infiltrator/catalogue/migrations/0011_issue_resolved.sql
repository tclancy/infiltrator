-- Allow hand-logged issues to be resolved without deleting history.
ALTER TABLE issues ADD COLUMN resolved_at TEXT;
