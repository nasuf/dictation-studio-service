-- Explanations can also be read in Spanish, French and German.
alter table ai.video_insights drop constraint video_insights_output_language_check;
alter table ai.video_insights add constraint video_insights_output_language_check
    check (output_language in ('zh', 'en', 'ja', 'ko', 'es', 'fr', 'de'));
