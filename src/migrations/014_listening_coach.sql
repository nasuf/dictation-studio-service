-- Immutable observations. Word scores are client measurements, never entitlement decisions.
create table ai.coach_attempts (
    email text not null,
    event_id text not null,
    channel_id text not null,
    video_id text not null,
    transcript_hash text not null,
    sentence_index integer not null check (sentence_index >= 0),
    mode text not null check (mode in ('words','semantic')),
    language text not null,
    level smallint,
    first_try boolean not null,
    score smallint not null check (score between 0 and 100),
    units integer not null,
    skills text[] not null,
    errors text[] not null,
    impact boolean not null,
    dimensions jsonb,
    recorded_at timestamptz not null default now(),
    primary key(email,event_id)
);
create index coach_history on ai.coach_attempts(email,recorded_at desc);
create unique index coach_first on ai.coach_attempts(email,channel_id,video_id,transcript_hash,sentence_index,mode)
    where first_try;

-- One short-lived lease per learner. The remote model runs without holding a pool connection.
create table ai.report_leases (
    email text primary key, token uuid not null, started_at timestamptz not null default now()
);
create table ai.coach_reports (
    email text not null, fingerprint text not null, channel_id text not null, video_id text not null,
    title text not null, language text not null, content jsonb not null,
    created_at timestamptz not null default now(), primary key(email,fingerprint)
);
create index coach_reports_history on ai.coach_reports(email,created_at desc);
alter table ai.semantic_answers add column paired_score smallint check (paired_score between 0 and 100);
alter table ai.semantic_sessions add column summary_language text;
alter table ai.coach_attempts enable row level security;
alter table ai.coach_reports enable row level security;
alter table ai.report_leases enable row level security;
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on ai.coach_attempts, ai.coach_reports, ai.report_leases from anon, authenticated;
    end if;
end
$$;
alter table ai.semantic_sessions add column joint_retry_at timestamptz;
alter table ai.semantic_sessions add column reservation uuid;
alter table ai.semantic_sessions add column reserved_until timestamptz;
alter table ai.semantic_answers add column paired_snapshot jsonb;
alter table ai.report_leases add column fingerprint text;
