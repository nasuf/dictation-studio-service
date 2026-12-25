-- The safety check of a retelling runs after it is saved: 'checking' until it is done, 'blocked' when the
-- text can't be used (never scored, and not shown as an answer until it is rewritten), else null.
alter table ai.semantic_answers add column check_state text check (check_state in ('checking', 'blocked'));
