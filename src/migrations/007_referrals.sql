-- Invite-code referrals. Each user has one invite code; a user who hasn't paid may bind one code.
-- Their first paid order is discounted and rewards the inviter once. referrals holds the state,
-- referral_events every step (the audit trail the admin pages read).

create table billing.invite_codes (
    email       text primary key,
    code        text not null unique,   -- 6 chars from an alphabet without 0/O/1/I, uppercase
    created_at  timestamptz not null default now()
);

create table billing.referrals (
    invitee_email   text primary key,         -- one binding per account
    inviter_email   text not null,
    code            text not null,
    bound_at        timestamptz not null default now(),
    -- signup: at their first login; link: a later login through an invite link; manual: typed on the upgrade page
    bind_source     text not null check (bind_source in ('signup', 'link', 'manual')),
    -- Set when the invitee's first discounted order is paid
    first_order_id  text unique references billing.zpay_orders (order_id),
    discount        numeric(3, 2) check (discount > 0 and discount < 1),  -- 0.80 or 0.70, as charged
    regular_amount  text,                     -- the price before the discount
    paid_amount     text,
    paid_at         timestamptz,
    -- The inviter's reward, decided by their status when that order was paid
    reward_type     text check (reward_type in ('membership', 'ai', 'none')),
    reward_days     integer check (reward_days >= 0),
    rewarded_at     timestamptz,
    check ((first_order_id is null) = (paid_at is null)),
    check ((rewarded_at is null) = (reward_type is null))
);
create index referrals_inviter_idx on billing.referrals (inviter_email);

create table billing.referral_events (
    id              bigserial primary key,
    -- bound, bind_rejected, first_order_paid, rewarded, extra_discounted_order
    event           text not null,
    invitee_email   text not null,
    inviter_email   text,
    code            text,
    order_id        text,
    detail          jsonb not null default '{}'::jsonb,
    created_at      timestamptz not null default now()
);
create index referral_events_invitee_idx on billing.referral_events (invitee_email, id);
create index referral_events_inviter_idx on billing.referral_events (inviter_email, id);

alter table billing.invite_codes enable row level security;
alter table billing.referrals enable row level security;
alter table billing.referral_events enable row level security;

-- The Supabase API roles must never reach billing data (they don't exist on a plain Postgres)
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on all tables in schema billing from anon, authenticated;
    end if;
end
$$;
