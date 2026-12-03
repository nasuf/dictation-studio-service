-- AI video insights (overview + per-sentence translation and notes), generated in advance and shared,
-- and the videos whose overview a trial user has unlocked.

create schema if not exists ai;

create table ai.video_insights (
    channel_id      text not null,
    video_id        text not null,
    -- md5 of the transcript JSON it was generated from; a different hash means the transcript was edited
    transcript_hash text not null,
    language        text not null,
    model           text not null,
    overview        jsonb not null check (jsonb_typeof(overview) = 'object'),
    -- one entry per transcript sentence, same order: {translation_zh, words, note_zh} or null
    sentences       jsonb not null check (jsonb_typeof(sentences) = 'array'),
    usage           jsonb,
    created_at      timestamptz not null default now(),
    primary key (channel_id, video_id)
);

create table billing.ai_video_unlocks (
    email       text not null,
    channel_id  text not null,
    video_id    text not null,
    unlocked_at timestamptz not null default now(),
    primary key (email, channel_id, video_id)
);
create index ai_video_unlocks_recent_idx on billing.ai_video_unlocks (email, unlocked_at);

alter table ai.video_insights enable row level security;
alter table billing.ai_video_unlocks enable row level security;

do $$
begin
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on schema ai from anon, authenticated;
        revoke all on all tables in schema ai from anon, authenticated;
        revoke all on all tables in schema billing from anon, authenticated;
    end if;
end
$$;
