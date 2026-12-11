-- Semantic dictation: the learner retells each sentence in their own words (in the video's language or
-- their explanation language) and the AI scores the meaning, five sentences at a time, then writes an
-- overall summary. One session per user and video; its first successful scoring counts one use of the
-- 'semantic_dictation' quota (billing.ai_usage), and charged records that it did.

create table ai.semantic_sessions (
    email           text not null,
    channel_id      text not null,
    video_id        text not null,
    started_at      timestamptz not null default now(),
    charged         boolean not null default false,
    -- The overall summary: written in the background (status 'generating', claimed at summary_started_at),
    -- with how many scored sentences it was written from
    summary_status  text check (summary_status in ('generating', 'ready', 'failed')),
    summary_started_at timestamptz,
    summary         jsonb check (summary is null or jsonb_typeof(summary) = 'object'),
    summary_scored  integer,
    summary_at      timestamptz,
    primary key (email, channel_id, video_id)
);

create table ai.semantic_answers (
    email           text not null,
    channel_id      text not null,
    video_id        text not null,
    sentence_index  integer not null check (sentence_index >= 0),
    -- The sentence as it was when answered, and the learner's retelling of it
    original        text not null,
    retelling       text not null check (length(retelling) between 1 and 1000),
    -- How many times this sentence was answered: re-answering is capped, as each answer is scored
    attempts        integer not null default 1,
    -- null until scored: {points, main_idea, details, accuracy, score, feedback}
    result          jsonb check (result is null or jsonb_typeof(result) = 'object'),
    -- Set while a scoring request has claimed the answer, so two requests never score it twice
    scoring_since   timestamptz,
    answered_at     timestamptz not null default now(),
    scored_at       timestamptz,
    primary key (email, channel_id, video_id, sentence_index),
    foreign key (email, channel_id, video_id) references ai.semantic_sessions on delete cascade
);
create index semantic_answers_pending_idx on ai.semantic_answers (email, channel_id, video_id) where result is null;

alter table ai.semantic_sessions enable row level security;
alter table ai.semantic_answers enable row level security;

do $$
begin
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on all tables in schema ai from anon, authenticated;
    end if;
end
$$;
