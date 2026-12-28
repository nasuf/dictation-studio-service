-- Ways to pay that an admin has switched off or on again. A method without a row is open. Only new orders ask.

create table billing.payment_methods (
    method      text primary key check (method in ('alipay', 'wechat', 'card', 'subscription')),
    is_open     boolean not null,
    updated_by  text not null,
    updated_at  timestamptz not null default now()
);

alter table billing.payment_methods enable row level security;
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on billing.payment_methods from anon, authenticated;
    end if;
end
$$;
