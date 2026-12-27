-- The audit trail of billing: what happened to an order, a subscription or a membership, when and through whom.
-- Never holds keys, card data or checkout links.

create table billing.audit_events (
    id          bigserial primary key,
    created_at  timestamptz not null default now(),
    event       text not null,     -- <category>.<what>, e.g. order.paid, webhook.subscription.renewed, admin.set_plan
    outcome     text not null default 'ok' check (outcome in ('ok', 'ignored', 'refused', 'failed')),
    source      text not null,     -- user, admin, webhook, status_check, reconcile, job
    actor       text,              -- who did it, when it wasn't the user concerned
    email       text,              -- the user concerned
    order_id    text,
    subscription_id text,          -- Waffo's id
    detail      jsonb not null default '{}'
);
create index audit_events_time_idx on billing.audit_events (created_at desc, id desc);
create index audit_events_order_idx on billing.audit_events (order_id text_pattern_ops);
create index audit_events_email_idx on billing.audit_events (email);

create function billing.audit_is_append_only() returns trigger language plpgsql as $$
begin
    raise exception 'billing.audit_events is append-only';
end
$$;
create trigger audit_events_append_only before update or delete on billing.audit_events
    for each row execute function billing.audit_is_append_only();

-- One timeline with what the older tables already record: plan changes, AI grants and invite codes
create view billing.audit_log with (security_invoker = true) as
select 'a' || id as id, created_at, event, outcome, source, actor, email, order_id, subscription_id, detail
from billing.audit_events
union all
select 'p' || id, to_timestamp(granted_at / 1000.0),
       case when source = 'expired' then 'membership.expired'
            when days_added is null then 'membership.changed' else 'membership.granted' end,
       'ok', source, null, email, order_id, null, jsonb_strip_nulls(jsonb_build_object('days', days_added, 'code', code))
from billing.plan_history
union all
select 'e' || id, to_timestamp(granted_at / 1000.0), 'membership.ai_granted', 'ok', source, null, email, order_id, null,
       jsonb_strip_nulls(jsonb_build_object('days', days_added, 'code', code))
from billing.entitlement_history
union all
select 'r' || id, created_at, 'referral.' || event, case when event = 'bind_rejected' then 'refused' else 'ok' end,
       'referral', null, invitee_email, order_id, null,
       detail || jsonb_strip_nulls(jsonb_build_object('inviter', inviter_email, 'code', code))
from billing.referral_events;

alter table billing.audit_events enable row level security;
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on billing.audit_events, billing.audit_log from anon, authenticated;
    end if;
end
$$;
