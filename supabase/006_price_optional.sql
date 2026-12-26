-- 006: 가격 없는 세일 이벤트 딜도 DB 에 넣어 댓글을 달 수 있게 한다.
-- db_sync.py 가 price_usd = null 인 행을 보내기 전에 반드시 먼저 실행한다(안 그러면 동기화 전체가 실패).
-- Supabase → SQL Editor 에 붙여 넣고 한 번 실행한다. 여러 번 실행해도 결과는 같다.

alter table deals alter column price_usd drop not null;

-- 확인: YES 가 나와야 한다.
select is_nullable from information_schema.columns
 where table_schema = 'public' and table_name = 'deals' and column_name = 'price_usd';
