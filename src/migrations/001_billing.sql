-- Membership plans, plan grants, ZPAY orders and redeem codes (moved from Redis).
-- Own schema: Supabase only exposes `public` through the anon key, and RLS is on as a second guard.
-- Timestamps are milliseconds since epoch (bigint), the format the API already uses.

create schema if not exists billing;

create table billing.user_plans (
    email       text primary key,
    -- {name, expireTime, nextPaymentTime, isRecurring, status, cancelledAt}, the object clients receive
    plan        jsonb not null check (jsonb_typeof(plan) = 'object' and plan ? 'name'),
    updated_at  timestamptz not null default now()
);

create table billing.plan_history (
    id          bigserial primary key,
    email       text not null references billing.user_plans (email),
    granted_at  bigint not null,
    days_added  integer,      -- null when the plan was set directly (admin set, expiry, cancellation)
    order_id    text unique,  -- a paid order grants a plan at most once
    code        text,
    -- zpay_order, code, stripe, admin, admin_set, stripe_cancel, expired, legacy (copied from Redis)
    source      text not null,
    created_at  timestamptz not null default now()
);
create index plan_history_email_idx on billing.plan_history (email, id);

create table billing.zpay_orders (
    order_id    text primary key,
    user_email  text not null,
    plan_name   text not null,
    duration    integer not null check (duration > 0),
    amount      text not null check (amount ~ '^[0-9]+(\.[0-9]{1,2})?$'),  -- exactly as signed for ZPAY
    pay_type    text not null,
    status      text not null check (status in ('pending', 'paid', 'failed', 'expired')),
    created_at  bigint not null,
    paid_at     bigint,
    trade_no    text,
    paid_source text,
    payment_url text,
    metadata    jsonb,
    plan_update_result jsonb,
    updated_at  timestamptz not null default now()
);
create index zpay_orders_user_idx on billing.zpay_orders (user_email, created_at desc);
create index zpay_orders_pending_idx on billing.zpay_orders (created_at) where status = 'pending';

create table billing.redeem_codes (
    code_part   text primary key,
    duration    text not null,
    days        integer not null check (days > 0),
    created_ts  double precision not null,  -- part of the code's hash, so it must round-trip exactly
    expires_at  timestamptz not null
);

alter table billing.user_plans enable row level security;
alter table billing.plan_history enable row level security;
alter table billing.zpay_orders enable row level security;
alter table billing.redeem_codes enable row level security;

-- The Supabase API roles must never reach billing data (they don't exist on a plain Postgres)
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on schema billing from anon, authenticated;
        revoke all on all tables in schema billing from anon, authenticated;
    end if;
end
$$;
