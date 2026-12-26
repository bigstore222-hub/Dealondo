-- 005: 댓글 상세 칸(주문 사이즈·국내 쇼핑몰)에도 링크를 못 넣게 한다.
-- 링크 금지가 본문(body)에만 있었다(003). 같은 패턴을 쓰되, 쇼핑몰 이름 'SSG.COM' 은 허용한다.
-- Supabase → SQL Editor 에 전체를 붙여 넣고 한 번 실행한다. 여러 번 실행해도 결과는 같다.

begin;

alter table comment_arrival  drop constraint if exists size_ordered_no_link;
alter table comment_arrival  add  constraint size_ordered_no_link
  check (size_ordered !~* '(https?://|www\.|\.com|\.kr|bit\.ly|a\.co)');

alter table comment_kr_price drop constraint if exists kr_shop_no_link;
alter table comment_kr_price add  constraint kr_shop_no_link
  check (kr_shop ~* '^\s*ssg\.com\s*$' or kr_shop !~* '(https?://|www\.|\.com|\.kr|bit\.ly|a\.co)');

commit;

-- 확인: 두 줄이 나와야 한다.
select conname, pg_get_constraintdef(oid) from pg_constraint
 where conname in ('size_ordered_no_link', 'kr_shop_no_link');
