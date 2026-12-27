-- Subscriptions paid through Waffo, as Waffo last had them. Access never depends on this table: every payment
-- is an order of its own in billing.zpay_orders and grants its days like any other.

create table billing.subscriptions (
    waffo_order_id text primary key,
    order_id    text not null references billing.zpay_orders (order_id),  -- our order of the first payment
    email       text not null,
    plan_name   text not null,
    duration    integer not null check (duration in (30, 365)),
    price       text not null,     -- what a renewal costs, in USD before tax
    environment text not null check (environment in ('test', 'prod')),
    -- active, canceling (paid until period_end), past_due, canceled, ...
    status      text not null,
    period_end  bigint,            -- ms since epoch
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now()
);
create index subscriptions_email_idx on billing.subscriptions (email);

alter table billing.subscriptions enable row level security;
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on billing.subscriptions from anon, authenticated;
    end if;
end
$$;
