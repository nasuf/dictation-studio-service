-- Insights in more than one explanation language (zh, en), generated on demand the first time a
-- user opens a video. The existing rows are the Chinese ones; their fields lose the _zh suffix
-- (summary_zh -> summary, translation_zh -> translation, meaning_zh -> meaning, ...).
--   output_language  the language the explanations are written in
--   status           generating (rows fill in batch by batch), ready, or failed
--   started_at       when the current generation began (the hourly generation cap counts these);
--   started_at       also identifies the generation that owns the row: its writes only land while it matches
--   updated_at       last write; a generating row that stops updating was interrupted

alter table ai.video_insights add column output_language text not null default 'zh'
    check (output_language in ('zh', 'en'));
alter table ai.video_insights alter column output_language drop default;
alter table ai.video_insights add column status text not null default 'ready'
    check (status in ('generating', 'ready', 'failed'));
alter table ai.video_insights add column started_at timestamptz;
alter table ai.video_insights add column updated_at timestamptz not null default now();
-- Empty until the overview call of a generation returns
alter table ai.video_insights alter column overview drop not null;

alter table ai.video_insights drop constraint video_insights_pkey;
alter table ai.video_insights add primary key (channel_id, video_id, output_language);
create index video_insights_started_idx on ai.video_insights (started_at);

update ai.video_insights set
    overview = replace(replace(replace(replace(overview::text,
        '"summary_zh":', '"summary":'), '"reason_zh":', '"reason":'),
        '"listening_tips_zh":', '"listening_tips":'), '"meaning_zh":', '"meaning":')::jsonb,
    sentences = replace(replace(replace(sentences::text,
        '"translation_zh":', '"translation":'), '"note_zh":', '"note":'), '"meaning_zh":', '"meaning":')::jsonb,
    started_at = created_at;
