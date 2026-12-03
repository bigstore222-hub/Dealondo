-- =====================================================================
-- 002 — 딜 상세(deal.html) 댓글 기능용 보강 (2026-11-30)
-- schema.sql 을 실행한 DB 에 한 번만 실행한다. (SQL Editor 에 전체 붙여넣고 Run)
--
--  1) 보안: 딜·몰·브랜드 표는 누구나 읽기만 가능 (쓰기는 GitHub Actions 의 service_role 만)
--     → schema.sql 만으로는 공개 키(anon)로 딜 표를 고치거나 지울 수 있었다
--  2) 로그인하면 프로필(닉네임) 자동 생성
--  3) 댓글 작성은 post_comment() 함수 하나로만 (댓글 + 숫자 칸을 한 번에, 검증 포함)
--     → 사용자가 '도움돼요 수'·'숨김 상태' 같은 칸을 직접 고치지 못하게 직접 쓰기 권한은 막는다
--  4) 집계 트리거는 관리자 권한으로 실행 (남의 댓글 '해결됨' 표시·작성자 집계가 RLS 에 막히지 않게)
--  5) 배대지 목록 기본값
-- =====================================================================

-- 1) 기준 정보 표: 읽기 전용 공개 -------------------------------------------
alter table stores     enable row level security;
alter table brands     enable row level security;
alter table forwarders enable row level security;
alter table products   enable row level security;
alter table deals      enable row level security;
create policy "공개 읽기" on stores     for select using (true);
create policy "공개 읽기" on brands     for select using (true);
create policy "공개 읽기" on forwarders for select using (true);
create policy "공개 읽기" on products   for select using (true);
create policy "공개 읽기" on deals      for select using (true);

-- 2) 로그인 시 프로필 자동 생성 ---------------------------------------------
create or replace function handle_new_user() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  insert into profiles (id, nickname)
  values (new.id, '직구러' || substr(replace(new.id::text, '-', ''), 1, 6))
  on conflict (id) do nothing;
  return new;
end $$;
drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
  after insert on auth.users for each row execute function handle_new_user();

-- 이미 가입한 사용자가 있으면 프로필 채우기
insert into profiles (id, nickname)
select u.id, '직구러' || substr(replace(u.id::text, '-', ''), 1, 6) from auth.users u
on conflict (id) do nothing;

-- 3) 직접 쓰기 권한 정리 -----------------------------------------------------
drop policy if exists "로그인 사용자 본인 댓글 작성" on comments;
drop policy if exists "본인 댓글 10분 내 수정" on comments;
drop policy if exists "본인 댓글 숫자칸 작성" on comment_arrival;
drop policy if exists "본인 댓글 숫자칸 작성" on comment_return;
drop policy if exists "본인 댓글 숫자칸 작성" on comment_kr_price;
drop policy if exists "본인 프로필 수정" on profiles;
-- 투표·신고는 직접 쓰기 유지(본인 것만). 투표 취소용 삭제만 추가
create policy "본인 투표 취소" on comment_votes for delete using (auth.uid() = user_id);

-- 댓글 쓰기: 이 함수로만
create or replace function post_comment(
  p_deal_id   text,
  p_tag       comment_tag,
  p_body      text,
  p_parent_id bigint default null,
  p_detail    jsonb  default '{}'::jsonb
) returns bigint
language plpgsql security definer set search_path = public as $$
declare
  uid uuid := auth.uid();
  cid bigint;
  d   jsonb := coalesce(p_detail, '{}'::jsonb);
begin
  if uid is null then
    raise exception '로그인이 필요해요';
  end if;
  if exists (select 1 from profiles where id = uid and banned_until > now()) then
    raise exception '댓글 작성이 제한된 계정이에요';
  end if;
  if not exists (select 1 from profiles where id = uid) then
    insert into profiles (id, nickname) values (uid, '직구러' || substr(replace(uid::text, '-', ''), 1, 6));
  end if;
  if not exists (select 1 from deals where id = p_deal_id) then
    raise exception '이 딜은 아직 댓글 준비 중이에요. 몇 분 뒤 다시 시도해 주세요';
  end if;
  if p_parent_id is not null and p_tag <> 'question' then
    p_tag := 'question';      -- 답글은 질문 스레드에 속한다
  end if;

  insert into comments (deal_id, user_id, parent_id, tag, body)
  values (p_deal_id, uid, p_parent_id, p_tag, btrim(coalesce(p_body, '')))
  returning id into cid;

  if p_parent_id is null and p_tag = 'arrival' then
    insert into comment_arrival (comment_id, forwarder_id, ship_fee_usd, duty_paid_krw, days_to_arrive, size_ordered, fit)
    values (cid,
            nullif(d->>'forwarder_id', '')::smallint,
            nullif(d->>'ship_fee_usd', '')::numeric,
            nullif(d->>'duty_paid_krw', '')::integer,
            nullif(d->>'days_to_arrive', '')::smallint,
            left(nullif(d->>'size_ordered', ''), 20),
            nullif(d->>'fit', '')::size_fit);
  elsif p_parent_id is null and p_tag = 'return' then
    if coalesce(d->>'method', '') = '' or coalesce(d->>'result', '') = '' then
      raise exception '반품 방법과 결과를 골라 주세요';
    end if;
    insert into comment_return (comment_id, method, result, cost_usd, days_to_refund)
    values (cid, (d->>'method')::return_method, (d->>'result')::return_result,
            nullif(d->>'cost_usd', '')::numeric, nullif(d->>'days_to_refund', '')::smallint);
  elsif p_parent_id is null and p_tag = 'kr_price' then
    if coalesce(d->>'kr_price_krw', '') = '' or coalesce(d->>'kr_shop', '') = '' then
      raise exception '국내 쇼핑몰과 가격을 입력해 주세요';
    end if;
    insert into comment_kr_price (comment_id, kr_price_krw, kr_shop)
    values (cid, (d->>'kr_price_krw')::integer, left(d->>'kr_shop', 30));
  end if;
  return cid;
exception
  when invalid_text_representation or numeric_value_out_of_range or check_violation then
    raise exception '입력한 숫자를 확인해 주세요';
end $$;

revoke all on function post_comment(text, comment_tag, text, bigint, jsonb) from public, anon;
grant execute on function post_comment(text, comment_tag, text, bigint, jsonb) to authenticated;

-- 4) 집계 트리거는 관리자 권한으로 ------------------------------------------
alter function comments_before_insert() security definer set search_path = public;
alter function comments_after_insert()  security definer set search_path = public;
alter function reports_after_insert()   security definer set search_path = public;
alter function votes_after_insert()     security definer set search_path = public;

-- 투표 취소 시 집계 되돌리기
create or replace function votes_after_delete() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  update comments set helpful_count = greatest(helpful_count - 1, 0) where id = old.comment_id;
  update profiles set helpful_count = greatest(helpful_count - 1, 0)
   where id = (select user_id from comments where id = old.comment_id);
  return null;
end $$;
drop trigger if exists trg_votes_after_delete on comment_votes;
create trigger trg_votes_after_delete
  after delete on comment_votes for each row execute function votes_after_delete();

-- 자기 댓글에는 '도움돼요' 금지
create or replace function votes_before_insert() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if exists (select 1 from comments where id = new.comment_id and user_id = new.user_id) then
    raise exception '내 댓글에는 누를 수 없어요';
  end if;
  return new;
end $$;
drop trigger if exists trg_votes_before_insert on comment_votes;
create trigger trg_votes_before_insert
  before insert on comment_votes for each row execute function votes_before_insert();

-- 5) 배대지 기본 목록 ---------------------------------------------------------
insert into forwarders (slug, name) values
  ('malltail', '몰테일'), ('ohmyzip', '오마이집'), ('iporter', '아이포터'),
  ('nygirls', '뉴욕걸즈'), ('ehanex', '이하넥스'), ('etc', '기타 배대지')
on conflict (slug) do nothing;
