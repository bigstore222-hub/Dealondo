-- =====================================================================
-- 딜온도 댓글 · 후기 모음 DB 설계 (Supabase / PostgreSQL 기준)
-- 2026-11-26 초안
--
-- 원칙
--  1) 딜 등록은 엔진만 한다. 사용자는 댓글만 쓴다.
--  2) 댓글은 태그 4종 중 하나를 고른다: 도착후기 / 반품 / 국내가비교 / 질문
--  3) 댓글은 딜에 달지만, 태그에 따라 몰·상품·브랜드 페이지로 "모인다".
--     (딜이 끝나도 지식은 몰·상품·브랜드에 남는다)
--  4) 도착후기·반품·국내가비교는 숫자 칸을 함께 받아 통계로 만든다.
--     (자유글만 있으면 "평균 배송 9일" 같은 집계가 불가능)
--  5) 사람 손 없이 돌아가야 하므로 신고 누적 자동 숨김, 작성 속도 제한,
--     링크 제한을 DB 차원에서 건다.
-- =====================================================================

-- ---------------------------------------------------------------------
-- 0. 열거형
-- ---------------------------------------------------------------------
create type comment_tag     as enum ('arrival', 'return', 'kr_price', 'question');
create type comment_status  as enum ('visible', 'hidden', 'deleted');
create type size_fit        as enum ('small', 'true', 'large');          -- 작게 나옴 / 정사이즈 / 크게 나옴
create type return_method   as enum ('us_direct', 'via_forwarder', 'store_label', 'not_possible');
create type return_result   as enum ('refunded', 'partial', 'denied', 'pending');
create type deal_status     as enum ('live', 'expired', 'removed');

-- ---------------------------------------------------------------------
-- 1. 기준 정보 (엔진이 채움)
-- ---------------------------------------------------------------------
create table stores (                      -- 쇼핑몰: 반품·배송 지식의 주인
  id              bigint generated always as identity primary key,
  slug            text unique not null,    -- 'nordstromrack'
  name            text not null,           -- 'Nordstrom Rack'
  domain          text unique not null,    -- 'nordstromrack.com' (공식몰 확인용)
  ships_to_kr     boolean,                 -- 한국 직배송 여부(null=미확인)
  free_return     boolean,
  policy_note     text,                    -- 엔진/운영자가 적는 반품 정책 한 줄
  created_at      timestamptz not null default now()
);

create table brands (                      -- 브랜드: 위키의 정문 (사이즈·직구 가치·판매처 비교)
  id              bigint generated always as identity primary key,
  slug            text unique not null,    -- 'adidas'
  name            text not null,
  official_store_id bigint references stores(id)  -- 공식몰(adidas.com 등). 이 몰은 따로 몰 페이지를 만들지 않고 브랜드 페이지에 합친다
);

create table forwarders (                  -- 배대지
  id              smallint generated always as identity primary key,
  slug            text unique not null,    -- 'malltail'
  name            text not null            -- '몰테일'
);

create table products (                    -- 상품: 국내가 비교·사이즈 후기의 주인
  id              bigint generated always as identity primary key,
  store_id        bigint not null references stores(id),
  brand_id        bigint references brands(id),
  product_key     text not null,           -- 아마존 ASIN, 나이키 스타일코드(DD1391-100) 등
  title           text not null,
  category        text,                    -- 엔진 카테고리(fashion, electronics ...)
  created_at      timestamptz not null default now(),
  unique (store_id, product_key)           -- 같은 상품이 다시 딜로 뜨면 같은 행에 연결
);

create table deals (                       -- 딜: 엔진이 올린 글 (deals.json 항목과 1:1)
  id              text primary key,        -- 기존 deals.json id 그대로 사용
  store_id        bigint references stores(id),     -- 판매처 미확인(dealnews 등)이면 null
  brand_id        bigint references brands(id),     -- 무명 브랜드면 null
  product_id      bigint references products(id),   -- 상품 식별 실패 시 null
  title           text not null,
  url             text not null,
  price_usd       numeric(10,2),           -- 세일 이벤트 딜은 null
  was_usd         numeric(10,2),
  arrival_krw_est integer,                 -- 한국 도착가(추정)
  duty_free       boolean,                 -- 면세 한도 안
  kr_usable_note  text,                    -- 댓글 위 고정 안내(전압·AS 등) — "답 없는 질문" 대책
  status          deal_status not null default 'live',
  posted_at       timestamptz not null default now(),
  expired_at      timestamptz
);
create index on deals (store_id, posted_at desc);
create index on deals (product_id);
create index on deals (brand_id, posted_at desc);

-- ---------------------------------------------------------------------
-- 2. 사용자 (Supabase auth.users 확장)
-- ---------------------------------------------------------------------
create table profiles (
  id              uuid primary key references auth.users(id) on delete cascade,
  nickname        text unique not null,
  trust_level     smallint not null default 0,   -- 0 신규, 1 일반, 2 기여자(배지)
  comment_count   integer not null default 0,
  helpful_count   integer not null default 0,    -- 받은 "도움돼요" 합계 → 배지·순위
  banned_until    timestamptz,
  created_at      timestamptz not null default now()
);

-- ---------------------------------------------------------------------
-- 3. 댓글 (공통)
--    store_id / brand_id / product_id 는 작성 시 딜에서 복사(트리거).
--    → 딜이 끝나도 몰·상품·브랜드 페이지에서 바로 조회 가능
-- ---------------------------------------------------------------------
create table comments (
  id              bigint generated always as identity primary key,
  deal_id         text not null references deals(id),
  user_id         uuid not null references profiles(id),
  parent_id       bigint references comments(id),  -- 질문에 대한 답(1단계만)
  tag             comment_tag not null,
  body            text not null check (char_length(body) between 2 and 1000),
  store_id        bigint references stores(id),
  brand_id        bigint references brands(id),
  product_id      bigint references products(id),
  status          comment_status not null default 'visible',
  helpful_count   integer not null default 0,
  report_count    integer not null default 0,
  resolved        boolean not null default false,  -- 질문: 답이 달렸는지
  created_at      timestamptz not null default now(),
  edited_at       timestamptz
);
create index on comments (deal_id, created_at);
create index on comments (store_id, tag, created_at desc) where status = 'visible';
create index on comments (product_id, tag, created_at desc) where status = 'visible';
create index on comments (brand_id, tag) where status = 'visible';

-- ---------------------------------------------------------------------
-- 4. 태그별 숫자 칸 (통계용) — 댓글 1개에 최대 1행
-- ---------------------------------------------------------------------
create table comment_arrival (             -- [도착후기]
  comment_id      bigint primary key references comments(id) on delete cascade,
  forwarder_id    smallint references forwarders(id),  -- null = 직배송
  ship_fee_usd    numeric(8,2),
  duty_paid_krw   integer,                 -- 실제 낸 관부가세 (0 = 면세)
  days_to_arrive  smallint check (days_to_arrive between 1 and 120),
  size_ordered    text,                    -- 'US 9', 'M'
  fit             size_fit                 -- 사이즈 체감
);

create table comment_return (              -- [반품]
  comment_id      bigint primary key references comments(id) on delete cascade,
  method          return_method not null,
  result          return_result not null,
  cost_usd        numeric(8,2),            -- 반품에 든 비용
  days_to_refund  smallint
);

create table comment_kr_price (            -- [국내가비교]
  comment_id      bigint primary key references comments(id) on delete cascade,
  kr_price_krw    integer not null check (kr_price_krw > 0),
  kr_shop         text not null,           -- '쿠팡', '무신사', '네이버' ...
  observed_at     date not null default current_date
  -- URL은 받지 않는다: 리퍼럴·스팸 링크 차단
);

-- ---------------------------------------------------------------------
-- 5. 반응 · 신고
-- ---------------------------------------------------------------------
create table comment_votes (               -- "도움돼요"
  comment_id      bigint references comments(id) on delete cascade,
  user_id         uuid references profiles(id) on delete cascade,
  created_at      timestamptz not null default now(),
  primary key (comment_id, user_id)
);

create table comment_reports (
  comment_id      bigint references comments(id) on delete cascade,
  reporter_id     uuid references profiles(id) on delete cascade,
  reason          text not null check (reason in ('spam','ad','abuse','wrong_info','etc')),
  created_at      timestamptz not null default now(),
  primary key (comment_id, reporter_id)
);

-- ---------------------------------------------------------------------
-- 6. 자동 운영 트리거
-- ---------------------------------------------------------------------
-- 6-1. 작성 시 딜의 몰·브랜드·상품을 복사 + 링크/속도 제한
create or replace function comments_before_insert() returns trigger
language plpgsql as $$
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

  -- 답글은 질문에만, 1단계만
  if new.parent_id is not null then
    if not exists (select 1 from comments p
                    where p.id = new.parent_id and p.tag = 'question' and p.parent_id is null) then
      raise exception '답글은 질문에만 달 수 있습니다';
    end if;
  end if;
  return new;
end $$;
create trigger trg_comments_before_insert
  before insert on comments for each row execute function comments_before_insert();

-- 6-2. 답글이 달리면 질문을 '해결'로 표시
create or replace function comments_after_insert() returns trigger
language plpgsql as $$
begin
  if new.parent_id is not null then
    update comments set resolved = true where id = new.parent_id;
  end if;
  update profiles set comment_count = comment_count + 1 where id = new.user_id;
  return null;
end $$;
create trigger trg_comments_after_insert
  after insert on comments for each row execute function comments_after_insert();

-- 6-3. 신고 3건이면 자동 숨김
create or replace function reports_after_insert() returns trigger
language plpgsql as $$
begin
  update comments
     set report_count = report_count + 1,
         status = case when report_count + 1 >= 3 then 'hidden' else status end
   where id = new.comment_id;
  return null;
end $$;
create trigger trg_reports_after_insert
  after insert on comment_reports for each row execute function reports_after_insert();

-- 6-4. 도움돼요 집계 (댓글 + 작성자)
create or replace function votes_after_insert() returns trigger
language plpgsql as $$
begin
  update comments set helpful_count = helpful_count + 1 where id = new.comment_id;
  update profiles set helpful_count = helpful_count + 1
   where id = (select user_id from comments where id = new.comment_id);
  return null;
end $$;
create trigger trg_votes_after_insert
  after insert on comment_votes for each row execute function votes_after_insert();

-- ---------------------------------------------------------------------
-- 7. 모음 페이지용 뷰 (태그마다 "주인"과 "유효기간"이 다르다)
--    도착후기 → 몰(배송·관부가세) + 브랜드(사이즈), 최근 12개월
--    반품     → 몰, 최근 24개월
--    국내가비교 → 상품, 최근 30일만 '현재 정보'
--    질문     → 딜에만 남김(모음 페이지에 안 올림)
-- ---------------------------------------------------------------------
create view store_review_stats as
select s.id as store_id, s.slug, s.name,
       count(a.comment_id)                                         as arrival_reviews,
       percentile_cont(0.5) within group (order by a.days_to_arrive) as median_days,
       avg((a.duty_paid_krw = 0)::int)                              as duty_free_rate,
       (select count(*) from comments c2 join comment_return r on r.comment_id = c2.id
         where c2.store_id = s.id and c2.status = 'visible'
           and c2.created_at > now() - interval '24 months')        as return_reviews,
       (select avg((r.result = 'refunded')::int) from comments c2
          join comment_return r on r.comment_id = c2.id
         where c2.store_id = s.id and c2.status = 'visible'
           and c2.created_at > now() - interval '24 months')        as refund_success_rate
  from stores s
  left join comments c on c.store_id = s.id and c.tag = 'arrival'
        and c.status = 'visible' and c.created_at > now() - interval '12 months'
  left join comment_arrival a on a.comment_id = c.id
 group by s.id;

create view brand_size_stats as
select c.brand_id,
       count(*)                          as fit_reviews,
       avg((a.fit = 'small')::int)       as small_rate,
       avg((a.fit = 'true')::int)        as true_rate,
       avg((a.fit = 'large')::int)       as large_rate
  from comments c join comment_arrival a on a.comment_id = c.id
 where c.status = 'visible' and a.fit is not null
   and c.created_at > now() - interval '12 months'
 group by c.brand_id;

create view product_kr_price_latest as
select c.product_id,
       min(k.kr_price_krw)  as lowest_kr_price_krw,
       count(*)             as reports,
       max(k.observed_at)   as last_seen
  from comments c join comment_kr_price k on k.comment_id = c.id
 where c.status = 'visible' and k.observed_at > current_date - 30
 group by c.product_id;

-- 엔진 딜 기록 기반: 브랜드 × 판매처 비교 (최근 90일) — 후기가 0건이어도 페이지 뼈대가 된다
create view brand_store_deal_stats as
select d.brand_id, d.store_id,
       count(*)                                                        as deals_90d,
       percentile_cont(0.5) within group (order by 1 - d.price_usd / d.was_usd) as median_discount,
       min(d.price_usd)                                                as lowest_price_usd,
       max(d.posted_at)                                                as last_deal_at
  from deals d
 where d.brand_id is not null
   and d.was_usd > d.price_usd
   and d.posted_at > now() - interval '90 days'
 group by d.brand_id, d.store_id;

-- ---------------------------------------------------------------------
-- 8. 접근 권한 (RLS)
-- ---------------------------------------------------------------------
alter table comments          enable row level security;
alter table comment_arrival   enable row level security;
alter table comment_return    enable row level security;
alter table comment_kr_price  enable row level security;
alter table comment_votes     enable row level security;
alter table comment_reports   enable row level security;
alter table profiles          enable row level security;

create policy "누구나 보이는 댓글 읽기" on comments for select using (status = 'visible');
create policy "로그인 사용자 본인 댓글 작성" on comments for insert
  with check (auth.uid() = user_id
              and not exists (select 1 from profiles p
                               where p.id = auth.uid() and p.banned_until > now()));
create policy "본인 댓글 10분 내 수정" on comments for update
  using (auth.uid() = user_id and created_at > now() - interval '10 minutes');

create policy "숫자칸 읽기" on comment_arrival  for select using (true);
create policy "숫자칸 읽기" on comment_return   for select using (true);
create policy "숫자칸 읽기" on comment_kr_price for select using (true);
create policy "본인 댓글 숫자칸 작성" on comment_arrival for insert
  with check (exists (select 1 from comments c where c.id = comment_id and c.user_id = auth.uid()));
create policy "본인 댓글 숫자칸 작성" on comment_return for insert
  with check (exists (select 1 from comments c where c.id = comment_id and c.user_id = auth.uid()));
create policy "본인 댓글 숫자칸 작성" on comment_kr_price for insert
  with check (exists (select 1 from comments c where c.id = comment_id and c.user_id = auth.uid()));

create policy "본인 투표" on comment_votes   for insert with check (auth.uid() = user_id);
create policy "투표 읽기" on comment_votes   for select using (true);
create policy "본인 신고" on comment_reports for insert with check (auth.uid() = reporter_id);

create policy "프로필 읽기" on profiles for select using (true);
create policy "본인 프로필 수정" on profiles for update using (auth.uid() = id);
-- stores / brands / products / deals / forwarders 는 엔진(service_role 키)만 쓰기
