-- The notebook words a trial user had explained: the trial explains TRIAL_GLOSSARY_WORDS words in all,
-- and an explained word stays explained
create table billing.ai_glossary_unlocks (
    email       text not null,
    word        text not null,
    unlocked_at timestamptz not null default now(),
    primary key (email, word)
);

alter table billing.ai_glossary_unlocks enable row level security;

do $$
begin
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on all tables in schema billing from anon, authenticated;
    end if;
end
$$;
