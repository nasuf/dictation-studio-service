-- A learner may still use an earlier transcript. Keep every existing row and
-- let old and new versions be generated independently, even in the same language.
-- Stop workers using the old three-column ON CONFLICT before applying this migration.
alter table ai.video_insights drop constraint video_insights_pkey;
alter table ai.video_insights add primary key (channel_id, video_id, output_language, transcript_hash);
