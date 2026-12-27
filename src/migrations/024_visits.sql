-- How many visits a day and where from. Counts only: nothing here says who visited.
create schema stats;
create table stats.visits (
    day date not null default (now() at time zone 'utc')::date,
    source text not null check (length(source) between 1 and 60),
    -- Whether someone had signed in with this browser before
    known boolean not null,
    visits integer not null default 1 check (visits > 0),
    primary key (day, source, known)
);
alter table stats.visits enable row level security;
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on schema stats from anon, authenticated;
        revoke all on stats.visits from anon, authenticated;
    end if;
end
$$;
