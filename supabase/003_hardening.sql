-- =====================================================================
-- 003 — 댓글 DB 보안 보강 (2026-12-01)
-- schema.sql → 002_comments_frontend.sql 을 실행한 DB 에 한 번만 실행한다.
-- 실행 전 Supabase → Database → Backups 에서 백업이 있는지 확인할 것.
-- 여러 번 실행해도 결과가 같도록(idempotent) 작성했다.
--
--  1) 신고 악용 방지: 가입 3일 미만 계정의 신고는 기록만 하고 자동 숨김 집계에서 뺀다
--     (구글 계정 3개만 만들면 아무 댓글이나 숨길 수 있던 문제). 자기 댓글 신고 금지.
--  2) '도움돼요' 부풀리기 방지: 가입 1일 미만 계정·숨김 댓글에는 누를 수 없다.
--  3) 답글은 같은 딜의 질문에만 달 수 있다(다른 딜 질문에 답글 금지).
--  4) 누가 어떤 댓글에 투표했는지는 본인 것만 보인다.
--  5) 프로필은 공개 칸만 읽기 허용(banned_until 등 운영 칸 숨김).
-- =====================================================================

-- 1) 신고 -------------------------------------------------------------------
create or replace function reports_before_insert() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if exists (select 1 from comments where id = new.comment_id and user_id = new.reporter_id) then
    raise exception '내 댓글은 신고할 수 없어요';
  end if;
  return new;
end $$;
drop trigger if exists trg_reports_before_insert on comment_reports;
create trigger trg_reports_before_insert
  before insert on comment_reports for each row execute function reports_before_insert();

-- 자동 숨김은 '가입 3일 이상' 계정의 신고만 센다. report_count 는 그 수만 반영한다.
create or replace function reports_after_insert() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if exists (select 1 from profiles p
              where p.id = new.reporter_id
                and p.created_at <= now() - interval '3 days'
                and (p.banned_until is null or p.banned_until <= now())) then
    update comments
       set report_count = report_count + 1,
           status = case when report_count + 1 >= 3 and status = 'visible' then 'hidden' else status end
     where id = new.comment_id;
  end if;
  return null;
end $$;

-- 2) 도움돼요 ----------------------------------------------------------------
create or replace function votes_before_insert() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if exists (select 1 from comments where id = new.comment_id and user_id = new.user_id) then
    raise exception '내 댓글에는 누를 수 없어요';
  end if;
  if not exists (select 1 from comments where id = new.comment_id and status = 'visible') then
    raise exception '이 댓글에는 누를 수 없어요';
  end if;
  if not exists (select 1 from profiles where id = new.user_id and created_at <= now() - interval '1 day') then
    raise exception '가입 후 하루가 지나면 누를 수 있어요';
  end if;
  return new;
end $$;

-- 3) 답글은 같은 딜의 질문에만 -------------------------------------------------
create or replace function comments_before_insert() returns trigger
language plpgsql security definer set search_path = public as $$
declare
  recent int;
begin
  select d.store_id, d.brand_id, d.product_id
    into new.store_id, new.brand_id, new.product_id
    from deals d where d.id = new.deal_id;

  -- 링크 금지 (리퍼럴·사기 링크 차단)
  if new.body ~* '(https?://|www\.|\.com|\.kr|bit\.ly|a\.co)' then
    raise exception '댓글에는 링크를 넣을 수 없습니다';
  end if;

  -- 속도 제한: 10분에 5개
  select count(*) into recent from comments
   where user_id = new.user_id and created_at > now() - interval '10 minutes';
  if recent >= 5 then
    raise exception '잠시 후 다시 작성해 주세요';
  end if;

  -- 답글은 같은 딜의 보이는 질문에만, 1단계만
  if new.parent_id is not null then
    if not exists (select 1 from comments p
                    where p.id = new.parent_id and p.tag = 'question' and p.parent_id is null
                      and p.deal_id = new.deal_id and p.status = 'visible') then
      raise exception '답글은 이 딜의 질문에만 달 수 있습니다';
    end if;
  end if;
  return new;
end $$;

-- 4) 투표 기록은 본인 것만 읽기 -------------------------------------------------
--    (deal.html 은 본인 투표만 조회한다: .eq('user_id', 본인))
drop policy if exists "투표 읽기" on comment_votes;
drop policy if exists "본인 투표 읽기" on comment_votes;
create policy "본인 투표 읽기" on comment_votes for select using (auth.uid() = user_id);

-- 5) 프로필은 공개 칸만 -------------------------------------------------------
--    deal.html·위키는 nickname 만 쓴다. 위키 빌드는 service_role 이라 영향 없음.
revoke select on profiles from anon, authenticated;
grant select (id, nickname, trust_level, comment_count, helpful_count, created_at)
  on profiles to anon, authenticated;

-- ---------------------------------------------------------------------
-- 실행 후 확인 (SQL Editor, 읽기만)
--   select tgname from pg_trigger where tgrelid = 'comment_reports'::regclass and not tgisinternal;
--     → trg_reports_after_insert, trg_reports_before_insert
--   select policyname, cmd from pg_policies where tablename = 'comment_votes';
--     → 본인 투표 (INSERT), 본인 투표 취소 (DELETE), 본인 투표 읽기 (SELECT)
--   select column_name from information_schema.column_privileges
--    where table_name = 'profiles' and grantee = 'anon' and privilege_type = 'SELECT';
--     → banned_until 이 없어야 함
-- 되돌리기가 필요하면 002 파일의 해당 함수 정의를 다시 실행하고,
--   grant select on profiles to anon, authenticated;
--   create policy "투표 읽기" on comment_votes for select using (true);
-- ---------------------------------------------------------------------
