-- Run this once in the Supabase SQL editor.
create table if not exists public.waitlist (
  email          text primary key,
  token          text not null unique default gen_random_uuid()::text,  -- Lets the same visitor add the optional answers once.
  tools          text,
  fear           text,
  policy_version text not null,                                         -- Which privacy policy they were shown.
  joined_at      timestamptz not null default now()
);

-- Only the site's own server may touch this. Supabase's public keys can neither read nor write it.
alter table public.waitlist enable row level security;
revoke all on public.waitlist from anon, authenticated;
grant select, insert, update, delete on public.waitlist to service_role;
