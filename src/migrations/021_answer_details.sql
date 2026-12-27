-- What one answer shows beyond its score: words matched and attempted per skill, stretches left out, the types
-- of difference, how often the sentence was played, and whether this was a second listen before the reveal.
-- NULL means the answer was measured before this existed. It then supports scores, but no skill conclusion.
alter table ai.coach_attempts add column details jsonb
    check (details is null or jsonb_typeof(details) = 'object');
alter table ai.listening_saved add column details jsonb
    check (details is null or jsonb_typeof(details) = 'object');
-- Saved answers are measured again, account by account, when the learner next opens the site.
alter table ai.listening_imports add column version smallint not null default 1;

create or replace view ai.listening_baseline with (security_invoker=true) as
select email,channel_id,video_id,transcript_hash,language,level,sentence_index,mode,score,units,skills,
       errors,impact,dimensions,wrong_words,meaning_points,recorded_at,recorded_at as available_at,false as saved,paired_score,
       details
from ai.coach_attempts where first_try
union all
select h.email,h.channel_id,h.video_id,h.transcript_hash,h.language,h.level,h.sentence_index,h.mode,h.score,
       h.units,h.skills,h.errors,h.impact,h.dimensions,h.wrong_words,h.meaning_points,
       coalesce(h.practiced_at,i.completed_at),i.completed_at,true,null::smallint,h.details
from ai.listening_saved h join ai.listening_imports i using(email)
where i.state='done' and not exists (
    select 1 from ai.coach_attempts a where a.first_try and a.email=h.email and a.channel_id=h.channel_id
      and a.video_id=h.video_id and a.transcript_hash=h.transcript_hash and a.sentence_index=h.sentence_index
      and a.mode=h.mode
);

create or replace view ai.listening_coverage with (security_invoker=true) as
with lines as (
    select email,language,channel_id,video_id,transcript_hash,sentence_index,
           bool_or(mode='words') as words,bool_or(mode='semantic') as semantic,bool_or(saved) as historical,
           min(recorded_at) as practiced_at,sum(units) as units,sum(score*units) as credit,
           bool_or(mode='semantic' or coalesce((details->>'done')::boolean,true)) as complete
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
       min(practiced_at) filter(where n=5) as qualified_at,count(*) filter(where complete) as complete
from ranked group by email,language,channel_id,video_id,transcript_hash;
