-- Waffo: orders in USD next to the ZPAY ones, and a record of the safety checks before AI generation.

-- One table for the orders of every provider: referrals and plan grants refer to it by order id
alter table billing.zpay_orders add column provider text not null default 'zpay'
    check (provider in ('zpay', 'waffo'));
alter table billing.zpay_orders add column currency text not null default 'CNY'
    check (currency in ('CNY', 'USD'));

-- What Waffo's Prompt Sift said about a text a user wrote. The text itself is not kept, only its hash, so
-- a text that was cleared lately isn't sent again.
create table ai.prompt_checks (
    id           bigserial primary key,
    email        text not null,
    kind         text not null,
    prompt_hash  text not null,
    request_id   text not null,
    action       text not null check (action in ('allow', 'review', 'block')),
    reason_code  text,
    created_at   timestamptz not null default now()
);
create index prompt_checks_cleared_idx on ai.prompt_checks (prompt_hash, created_at desc) where action = 'allow';

-- Each AI generation from users' text, with the checks that cleared it
create table ai.checked_generations (
    id           bigserial primary key,
    email        text not null,
    kind         text not null,
    reference    text not null,
    request_ids  text[] not null check (cardinality(request_ids) > 0),
    created_at   timestamptz not null default now()
);
alter table ai.prompt_checks enable row level security;
alter table ai.checked_generations enable row level security;
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on ai.prompt_checks, ai.checked_generations from anon, authenticated;
    end if;
end
$$;
