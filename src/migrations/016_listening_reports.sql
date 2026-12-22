-- Only newly recorded contrasts have word-level evidence. A NULL means "not measured".
alter table ai.coach_attempts add column wrong_words jsonb
    check (wrong_words is null or jsonb_typeof(wrong_words) = 'array');

-- Incremented by the INSERT that wins coach_first, never by a repeated delivery or a review.
create table ai.listening_sources (
    email text not null,
    language text not null,
    channel_id text not null,
    video_id text not null,
    transcript_hash text not null,
    sentences integer not null,
    units bigint not null,
    credit bigint not null,
    qualified_at timestamptz,
    primary key (email,language,channel_id,video_id,transcript_hash)
);

insert into ai.listening_sources(email,language,channel_id,video_id,transcript_hash,sentences,units,credit,qualified_at)
select email,language,channel_id,video_id,transcript_hash,count(*),sum(units),sum(units*score),
       min(recorded_at) filter (where position_in_video=5)
from (select *,row_number() over (partition by email,language,channel_id,video_id,transcript_hash
                                 order by recorded_at,event_id) as position_in_video
      from ai.coach_attempts where first_try and mode='words') a
group by email,language,channel_id,video_id,transcript_hash;

create table ai.listening_reports (
    id bigserial primary key,
    email text not null,
    language text not null,
    milestone integer not null check (milestone>=5),
    explanation_language text not null,
    trial boolean not null,
    sources jsonb not null,
    cutoff timestamptz not null default now(),
    state text not null check (state in ('pending','ready','failed')),
    claim uuid not null,
    claimed_at timestamptz not null default now(),
    attempts smallint not null default 1,
    -- One timestamp per reserved model invocation. Rule-only work never consumes global inference headroom.
    model_calls timestamptz[] not null default '{}',
    content jsonb,
    created_at timestamptz,
    read_at timestamptz,
    unique(email, language, milestone),
    check ((content is null) = (created_at is null)),
    check (state<>'ready' or content is not null)
);
-- Reserve the one account-wide free report before any model call. Failed work releases the slot.
create unique index one_listening_trial on ai.listening_reports(email) where trial and (state<>'failed' or content is not null);
create index listening_history on ai.listening_reports(email,created_at desc);
create index listening_claims on ai.listening_reports(claimed_at);
create table ai.listening_days (
    report_id bigint not null references ai.listening_reports(id) on delete cascade,
    day smallint not null check(day between 1 and 7),
    targets jsonb not null,
    started_at timestamptz not null default now(),
    completed_at timestamptz,
    primary key(report_id,day)
);

alter table ai.listening_sources enable row level security;
alter table ai.listening_reports enable row level security;
alter table ai.listening_days enable row level security;
do $$
begin
    if exists (select 1 from pg_roles where rolname='anon') then
        revoke all on ai.listening_sources, ai.listening_reports, ai.listening_days from anon, authenticated;
    end if;
end
$$;
