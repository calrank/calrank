-- 관리자 활동·접근 기록 + 현황 요약. 2026-12-01
-- 2026-12-01 운영 DB 에 적용 완료(migration admin_logs_v1). 기존 admin_v1.sql 의 admins·is_admin() 위에 얹습니다.
-- 원칙: 기록 테이블은 RLS 로 잠그고 anon/authenticated 에 직접 권한을 주지 않는다. 읽기·쓰기는 아래 security definer 함수로만 한다.

create table if not exists public.admin_audit (
  id bigserial primary key,
  at timestamptz not null default now(),
  actor uuid,                       -- 로그인하지 않은 접근이면 null
  kind text not null check (kind in ('access_ok', 'access_denied', 'action')),
  action text not null default '',  -- 예: poi_set:removed
  target text not null default ''   -- 예: 제보 id
);
create index if not exists admin_audit_at_idx on public.admin_audit (at desc);
alter table public.admin_audit enable row level security;
revoke all on table public.admin_audit from anon, authenticated;

-- 내부용: 기록 한 줄. 외부에서 직접 부르지 못한다.
create or replace function public.admin_log(p_kind text, p_action text, p_target text) returns void
language plpgsql security definer set search_path to 'public' as $$
begin
  -- 거부 기록은 하루 300줄까지만(악의적 반복으로 테이블이 불어나는 것을 막는다).
  if p_kind = 'access_denied' and (select count(*) from public.admin_audit
       where kind = 'access_denied' and at >= date_trunc('day', now())) >= 300 then
    return;
  end if;
  insert into public.admin_audit (actor, kind, action, target)
  values (auth.uid(), p_kind, left(coalesce(p_action, ''), 80), left(coalesce(p_target, ''), 80));
end $$;

-- 관리자 화면을 열 때 부른다. 운영자면 true(접근 성공 기록), 아니면 false(접근 거부 기록).
-- 로그인하지 않은 사람도 부를 수 있어야 거부 기록이 남는다. 반환값 외에는 아무 정보도 주지 않는다.
create or replace function public.admin_enter() returns boolean
language plpgsql security definer set search_path to 'public' as $$
declare ok boolean := public.is_admin();
begin
  perform public.admin_log(case when ok then 'access_ok' else 'access_denied' end, 'open', '');
  return ok;
end $$;

-- 최근 기록(운영자만).
create or replace function public.admin_audit_list(p_limit int default 200)
returns table(id bigint, at timestamptz, kind text, action text, target text, who text)
language sql stable security definer set search_path to 'public' as $$
  select a.id, a.at, a.kind, a.action, a.target,
         case when a.actor is null then '비로그인' else coalesce(p.display_name, '닉네임 없음') end
  from public.admin_audit a left join public.profiles p on p.id = a.actor
  where public.is_admin()
  order by a.id desc limit least(greatest(coalesce(p_limit, 200), 1), 500);
$$;

-- 현황 요약(운영자만): 최근 7일 단계 이벤트, 진행 중 실험 수, 제휴 상품 갱신, 오늘 접근 거부 수.
create or replace function public.admin_overview() returns jsonb
language plpgsql stable security definer set search_path to 'public' as $$
declare r jsonb;
begin
  if not public.is_admin() then return null; end if;
  select jsonb_build_object(
    'steps7d', coalesce((select jsonb_object_agg(target, n) from (
        select target, sum(n)::int as n from public.site_evt
        where kind = 'step' and day >= current_date - 7
          and target in ('gq-calc','gq-save','gu-view','gu-login','gu-submit','aff-view','aff-click')
        group by target) s), '{}'::jsonb),
    'experiments_active', (select count(*) from public.growth_experiments where status = 'active'),
    'affiliate_rows', (select count(*) from public.affiliate_products),
    'affiliate_last', (select max(updated_at) from public.affiliate_products),
    'denied_today', (select count(*) from public.admin_audit where kind = 'access_denied' and at >= date_trunc('day', now())),
    'denied_7d', (select count(*) from public.admin_audit where kind = 'access_denied' and at >= now() - interval '7 days')
  ) into r;
  return r;
end $$;

-- 기존 제보 상태 변경에 기록을 남긴다(본문은 admin_v1.sql 과 같고 기록 한 줄만 더했다).
create or replace function public.admin_poi_set(p_id bigint, p_status text) returns text language plpgsql security definer set search_path to 'public' as $$
begin
  if not public.is_admin() then return 'denied'; end if;
  if p_status not in ('live','removed') then return 'bad'; end if;
  update public.poi_user set status = p_status where id = p_id;
  if not found then return 'none'; end if;
  perform public.admin_log('action', 'poi_set:' || p_status, p_id::text);
  return 'ok';
end $$;

revoke all on function public.admin_log(text, text, text), public.admin_enter(), public.admin_audit_list(int), public.admin_overview() from public, anon, authenticated;
grant execute on function public.admin_enter() to anon, authenticated;
grant execute on function public.admin_audit_list(int), public.admin_overview() to authenticated;
revoke all on function public.admin_poi_set(bigint, text) from public, anon, authenticated;
grant execute on function public.admin_poi_set(bigint, text) to authenticated;
