-- 007: 자동 닉네임(ID 앞 6자리)이 겹치면 가입·첫 댓글이 실패하던 문제.
-- 겹치면 ID 를 한 글자씩 더 붙인다. Supabase → SQL Editor 에 전체를 붙여 넣고 한 번 실행한다.
-- 여러 번 실행해도 결과는 같다.

begin;

create or replace function profiles_unique_nickname() returns trigger
language plpgsql security definer set search_path = public as $$
declare
  hex text := replace(new.id::text, '-', '');
  n   int  := 7;
begin
  while n <= 32 and exists (select 1 from profiles where nickname = new.nickname and id <> new.id) loop
    new.nickname := '직구러' || substr(hex, 1, n);
    n := n + 1;
  end loop;
  return new;
end $$;

drop trigger if exists trg_profiles_unique_nickname on profiles;
create trigger trg_profiles_unique_nickname
  before insert on profiles for each row execute function profiles_unique_nickname();

commit;

-- 확인: 한 줄이 나와야 한다.
select tgname from pg_trigger where tgname = 'trg_profiles_unique_nickname';
