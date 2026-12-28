-- Prices an admin has changed; the others are the defaults in payments/prices.py. Orders and subscriptions keep the
-- price they were made with. offer_price: what a lifetime plan costs until its offer ends.

create table billing.prices (
    list         text not null check (list in ('CNY', 'USD', 'USD_RENEWING')),
    plan         text not null check (plan in ('Premium', 'AI')),
    duration     integer not null,
    price        numeric(10, 2) not null check (price > 0),
    offer_price  numeric(10, 2) check (offer_price > 0 and offer_price <= price),
    updated_by   text not null,
    updated_at   timestamptz not null default now(),
    primary key (list, plan, duration)
);

alter table billing.prices enable row level security;
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on billing.prices from anon, authenticated;
    end if;
end
$$;
