-- Keep existing sessions and all their answers intact. A NULL hash identifies
-- legacy sessions, which retain their existing binding or the first edition.
alter table ai.semantic_sessions add column transcript_hash text;
