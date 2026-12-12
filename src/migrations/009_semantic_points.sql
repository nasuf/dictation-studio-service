-- Saving tokens in semantic dictation.
--
-- The meaning points of each sentence, shared by every learner of semantic dictation. They come from the
-- original sentence alone, so the first scoring of a sentence writes them (in the explanation language
-- they are worded in) and later scorings of that sentence, by anyone, send them instead of having the
-- model break the sentence down again. A changed subtitle (original) replaces them.

create table ai.semantic_points (
    channel_id      text not null,
    video_id        text not null,
    sentence_index  integer not null check (sentence_index >= 0),
    explanation_language text not null,
    original        text not null,
    -- The points' texts, main idea first
    points          jsonb not null check (jsonb_typeof(points) = 'array' and jsonb_array_length(points) > 0),
    created_at      timestamptz not null default now(),
    primary key (channel_id, video_id, sentence_index, explanation_language)
);

-- A retelling written word for word the same as one already scored for the sentence (often the
-- subtitle typed back) gets that score again without a model call. The score's feedback is worded in
-- the explanation language, so it is reused only within that language; rows from before this have none.
alter table ai.semantic_answers add column explanation_language text;
create index semantic_answers_scored_idx on ai.semantic_answers (channel_id, video_id, sentence_index)
    where result is not null;

alter table ai.semantic_points enable row level security;

do $$
begin
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on ai.semantic_points from anon, authenticated;
    end if;
end
$$;
