-- Preserve previous stage documents, including their original data cutoffs and training days.
alter table ai.coach_attempts add column meaning_points jsonb;
alter table ai.coach_attempts add column paired_score smallint check(paired_score between 0 and 100);
alter table ai.listening_days add column report_view text not null default 'words'
    check (report_view in ('words','semantic','combined'));
alter table ai.listening_days drop constraint listening_days_pkey;
alter table ai.listening_days add primary key (report_id, report_view, day);

-- Saved progress is not a verified first attempt. Publish one account's import atomically.
create table ai.listening_imports (
    email text primary key,
    state text not null check (state in ('pending','done','failed')),
    token uuid not null,
    touched_at timestamptz not null default now(),
    completed_at timestamptz
);
create table ai.listening_saved (
    email text not null,
    channel_id text not null, video_id text not null, transcript_hash text not null,
    language text not null, level smallint, sentence_index integer not null check(sentence_index>=0),
    mode text not null check(mode in ('words','semantic')),
    score smallint not null check(score between 0 and 100), units integer not null,
    skills text[] not null, errors text[] not null, impact boolean not null,
    dimensions jsonb, wrong_words jsonb, meaning_points jsonb, practiced_at timestamptz,
    primary key(email,channel_id,video_id,transcript_hash,sentence_index,mode)
);

-- A sentence can supply evidence for two kinds of assessment but earns progress only once.
-- The verified first answer always wins over a historical snapshot of the same exercise.
create view ai.listening_baseline with (security_invoker=true) as
select email,channel_id,video_id,transcript_hash,language,level,sentence_index,mode,score,units,skills,
       errors,impact,dimensions,wrong_words,meaning_points,recorded_at,recorded_at as available_at,false as saved,paired_score
from ai.coach_attempts where first_try
union all
select h.email,h.channel_id,h.video_id,h.transcript_hash,h.language,h.level,h.sentence_index,h.mode,h.score,
       h.units,h.skills,h.errors,h.impact,h.dimensions,h.wrong_words,h.meaning_points,
       coalesce(h.practiced_at,i.completed_at),i.completed_at,true,null::smallint
from ai.listening_saved h join ai.listening_imports i using(email)
where i.state='done' and not exists (
    select 1 from ai.coach_attempts a where a.first_try and a.email=h.email and a.channel_id=h.channel_id
      and a.video_id=h.video_id and a.transcript_hash=h.transcript_hash and a.sentence_index=h.sentence_index
      and a.mode=h.mode
);

create view ai.listening_coverage with (security_invoker=true) as
with lines as (
    select email,language,channel_id,video_id,transcript_hash,sentence_index,
           bool_or(mode='words') as words,bool_or(mode='semantic') as semantic,bool_or(saved) as historical,
           min(recorded_at) as practiced_at,sum(units) as units,sum(score*units) as credit
    from ai.listening_baseline
    group by email,language,channel_id,video_id,transcript_hash,sentence_index
), ranked as (
    select *,row_number() over (
        partition by email,language,channel_id,video_id,transcript_hash order by practiced_at,sentence_index
    ) as n from lines
)
select email,language,channel_id,video_id,transcript_hash,count(*) as sentences,
       count(*) filter(where words) as words,count(*) filter(where semantic) as semantic,
       count(*) filter(where historical) as saved,sum(units)::bigint as units,sum(credit)::bigint as credit,
       min(practiced_at) filter(where n=5) as qualified_at
from ranked group by email,language,channel_id,video_id,transcript_hash;

-- Report retellings must not replace a user's original semantic answer. Store the
-- result and a normalized answer fingerprint only, never a second copy of their text.
create table ai.listening_retries (
    id bigserial primary key, email text not null, channel_id text not null, video_id text not null,
    transcript_hash text not null, sentence_index integer not null,
    signature text not null, state text not null check(state in ('pending','ready','failed')),
    started_at timestamptz not null default now(), result jsonb,
    unique(email,channel_id,video_id,transcript_hash,sentence_index,signature)
);
create index listening_retry_window on ai.listening_retries(email,started_at desc);
alter table ai.listening_imports enable row level security;
alter table ai.listening_saved enable row level security;
alter table ai.listening_retries enable row level security;
do $$
begin
    if exists (select 1 from pg_roles where rolname='anon') then
        revoke all on ai.listening_imports,ai.listening_saved,ai.listening_retries,
            ai.listening_baseline,ai.listening_coverage from anon,authenticated;
    end if;
end
$$;
alter table ai.listening_retries add column model_used boolean not null default true;
alter table ai.listening_retries add column failures smallint not null default 0;
