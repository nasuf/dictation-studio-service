-- A word may have different senses, or different learner answers, in two sentences.
-- Keep a reference to the learner's immutable edition, never a second copy of the subtitles.
create table ai.word_contexts (
    email            text not null,
    word             text not null,
    channel_id       text not null,
    video_id         text not null,
    transcript_hash  text not null,
    sentence_index   integer not null check (sentence_index >= 0),
    typed            text not null default '',
    saved_at         timestamptz not null default now(),
    primary key (email, word, channel_id, video_id, transcript_hash, sentence_index)
);

alter table ai.word_contexts enable row level security;
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on ai.word_contexts from anon, authenticated;
    end if;
end
$$;

-- Explicitly chosen explanation languages get independent, on-demand cache rows.
alter table ai.video_insights drop constraint video_insights_output_language_check;
alter table ai.video_insights add constraint video_insights_output_language_check
    check (output_language in ('zh', 'en', 'ja', 'ko'));
