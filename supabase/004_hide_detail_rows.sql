-- 004: 숨김·삭제 댓글의 상세 칸(도착후기·반품·국내가)을 공개 읽기에서 뺀다.
-- 기존 "숫자칸 읽기" 정책이 using (true) 라서 댓글이 숨겨져도 상세 칸은 누구나 읽을 수 있었다.
-- Supabase → SQL Editor 에 전체를 붙여 넣고 한 번 실행한다. 여러 번 실행해도 결과는 같다.

begin;

drop policy if exists "숫자칸 읽기" on comment_arrival;
drop policy if exists "숫자칸 읽기" on comment_return;
drop policy if exists "숫자칸 읽기" on comment_kr_price;

create policy "숫자칸 읽기" on comment_arrival for select
  using (exists (select 1 from comments c where c.id = comment_id and c.status = 'visible'));
create policy "숫자칸 읽기" on comment_return for select
  using (exists (select 1 from comments c where c.id = comment_id and c.status = 'visible'));
create policy "숫자칸 읽기" on comment_kr_price for select
  using (exists (select 1 from comments c where c.id = comment_id and c.status = 'visible'));

commit;

-- 확인: 세 줄이 나오고 qual 에 status = 'visible' 이 보여야 한다.
select tablename, policyname, qual from pg_policies
 where tablename in ('comment_arrival', 'comment_return', 'comment_kr_price') and cmd = 'SELECT';
