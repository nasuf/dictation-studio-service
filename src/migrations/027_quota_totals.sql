-- Free AI use is a total that never comes back; members' is counted per 30 days from the day their access began.
-- trial tells the two apart, so what was used as a member never uses up the free part, nor the other way round.

alter table billing.ai_usage add column trial boolean not null default false;
alter table ai.listening_retries add column trial boolean not null default false;

-- A free account whose five videos are in several languages gets its report from at least three of one language
alter table ai.listening_reports drop constraint listening_reports_milestone_check;
alter table ai.listening_reports add constraint listening_reports_milestone_check check (milestone >= 3);
