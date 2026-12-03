-- Paid add-ons that are separate from the membership plan, and the AI usage they meter.
-- Lifetime members keep unlimited dictation but have no AI entitlement until they buy one.

create table billing.entitlements (
    email       text not null,
    feature     text not null check (feature in ('ai')),
    expire_time bigint not null,  -- ms since epoch, same as plan expireTime
    updated_at  timestamptz not null default now(),
    primary key (email, feature)
);

create table billing.entitlement_history (
    id          bigserial primary key,
    email       text not null,
    feature     text not null,
    granted_at  bigint not null,
    days_added  integer not null,
    order_id    text unique,  -- a paid order grants at most once
    code        text,
    source      text not null,  -- zpay_order, code, admin
    created_at  timestamptz not null default now()
);
create index entitlement_history_email_idx on billing.entitlement_history (email, id);

-- One row per metered call: sentence analysis, shadowing grading, ...
create table billing.ai_usage (
    id          bigserial primary key,
    email       text not null,
    kind        text not null,
    units       integer not null default 1 check (units > 0),
    created_at  timestamptz not null default now()
);
create index ai_usage_email_kind_idx on billing.ai_usage (email, kind, created_at);

alter table billing.entitlements enable row level security;
alter table billing.entitlement_history enable row level security;
alter table billing.ai_usage enable row level security;

do $$
begin
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on all tables in schema billing from anon, authenticated;
    end if;
end
$$;
